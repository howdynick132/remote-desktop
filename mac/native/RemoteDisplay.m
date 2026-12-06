// Local-only, process-owned virtual monitor. Private CGVirtualDisplay API:
// runtime-gated, as used by DeskPad (https://github.com/Stengo/DeskPad).
// No capture/input permissions or modification of the capture app required.
#import <Cocoa/Cocoa.h>
#import <CoreGraphics/CoreGraphics.h>
#import <sys/file.h>
#import <sys/stat.h>
#import <sys/select.h>
#import <signal.h>
#import <unistd.h>

@interface RDDescriptor : NSObject
@property(strong) dispatch_queue_t queue;
@property(copy) NSString *name;
@property unsigned int maxPixelsWide, maxPixelsHigh, vendorID, productID, serialNum;
@property CGSize sizeInMillimeters;
@end
@interface RDMode : NSObject
- (instancetype)initWithWidth:(NSUInteger)width height:(NSUInteger)height refreshRate:(CGFloat)rate;
@end
@interface RDSettings : NSObject
@property(strong) NSArray *modes;
@property unsigned int hiDPI;
@end
@interface RDDisplay : NSObject
- (instancetype)initWithDescriptor:(id)descriptor;
- (BOOL)applySettings:(id)settings;
@property(readonly) CGDirectDisplayID displayID;
@end

static volatile sig_atomic_t stopping = 0;
static void stopSignal(int signalNumber) { stopping = 1; }
static void tick(double seconds) {
    // A CLI's CFRunLoop may have no sources and return immediately. Always
    // yield real wall time for WindowServer (and never busy-spin a CPU core).
    CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0, true);
    usleep((useconds_t)(seconds * 1000000));
}
static NSString *uuid(CGDirectDisplayID display) {
    CFUUIDRef value = CGDisplayCreateUUIDFromDisplayID(display);
    if (!value) return @"";
    NSString *text = CFBridgingRelease(CFUUIDCreateString(NULL, value));
    CFRelease(value); return text;
}
static NSArray *snapshot(void) {
    CGDirectDisplayID ids[32]; uint32_t count = 0;
    CGGetOnlineDisplayList(31, ids, &count);
    // A newly created mirror source may not yet appear in the online list.
    BOOL hasMain = NO;
    for (uint32_t i = 0; i < count; i++) hasMain |= ids[i] == CGMainDisplayID();
    if (!hasMain) ids[count++] = CGMainDisplayID();
    NSMutableArray *rows = [NSMutableArray array];
    for (uint32_t i = 0; i < count; i++) {
        CGDirectDisplayID display = ids[i];
        CGDisplayModeRef mode = CGDisplayCopyDisplayMode(display);
        if (!mode) continue;
        CGRect rect = CGDisplayBounds(display);
        [rows addObject:@{@"id":@(display), @"uuid":uuid(display),
            @"width":@(CGDisplayModeGetWidth(mode)), @"height":@(CGDisplayModeGetHeight(mode)),
            @"pixelWidth":@(CGDisplayModeGetPixelWidth(mode)), @"pixelHeight":@(CGDisplayModeGetPixelHeight(mode)),
            @"mode":@(CGDisplayModeGetIODisplayModeID(mode)), @"hz":@(CGDisplayModeGetRefreshRate(mode)),
            @"x":@(rect.origin.x), @"y":@(rect.origin.y),
            @"mirror":@(CGDisplayMirrorsDisplay(display)), @"main":@(display == CGMainDisplayID())}];
        CFRelease(mode);
    }
    return rows;
}
static void output(NSDictionary *value) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:value options:0 error:nil];
    fwrite(data.bytes, 1, data.length, stdout); fputc('\n', stdout); fflush(stdout);
}
static CGDirectDisplayID currentID(NSString *savedUUID) {
    for (NSDictionary *row in snapshot())
        if ([row[@"uuid"] isEqual:savedUUID]) return [row[@"id"] unsignedIntValue];
    return kCGNullDirectDisplay;
}
static BOOL restore(NSArray *saved) {
    CGDisplayConfigRef config;
    if (CGBeginDisplayConfiguration(&config) != kCGErrorSuccess) return NO;
    BOOL ok = YES;
    for (NSDictionary *row in saved) {
        CGDirectDisplayID display = currentID(row[@"uuid"]);
        if (!display) continue; // Never resurrect unplugged external monitors.
        ok &= CGConfigureDisplayMirrorOfDisplay(config, display, kCGNullDirectDisplay) == 0;
        NSArray *modes = CFBridgingRelease(CGDisplayCopyAllDisplayModes(display,
            (__bridge CFDictionaryRef)@{(__bridge NSString *)kCGDisplayShowDuplicateLowResolutionModes:@YES}));
        for (id item in modes) {
            CGDisplayModeRef mode = (__bridge CGDisplayModeRef)item;
            if (CGDisplayModeGetIODisplayModeID(mode) == [row[@"mode"] unsignedIntValue]) {
                ok &= CGConfigureDisplayWithDisplayMode(config, display, mode, NULL) == 0; break;
            }
        }
        ok &= CGConfigureDisplayOrigin(config, display, [row[@"x"] intValue], [row[@"y"] intValue]) == 0;
    }
    for (NSDictionary *row in saved) {
        if (![row[@"mirror"] unsignedIntValue]) continue;
        CGDirectDisplayID display = currentID(row[@"uuid"]), source = 0;
        for (NSDictionary *candidate in saved)
            if ([candidate[@"id"] isEqual:row[@"mirror"]]) source = currentID(candidate[@"uuid"]);
        if (display && source) ok &= CGConfigureDisplayMirrorOfDisplay(config, display, source) == 0;
    }
    if (!ok) { CGCancelDisplayConfiguration(config); return NO; }
    return CGCompleteDisplayConfiguration(config, kCGConfigureForSession) == 0;
}
int main(int argc, const char *argv[]) { @autoreleasepool {
    umask(0077); signal(SIGPIPE, SIG_IGN);
    if (argc == 2 && strcmp(argv[1], "--list") == 0) {
        output(@{@"displays":snapshot()}); return 0;
    }
    if (argc != 4) { fputs("Usage: RemoteDisplay width height journal.json\n", stderr); return 2; }
    int width = atoi(argv[1]), height = atoi(argv[2]);
    if (width < 320 || height < 240 || width > 2560 || height > 1600 || width % 2 || height % 2) return 2;
    NSString *journal = [NSString stringWithUTF8String:argv[3]];
    int lock = open([[journal stringByAppendingString:@".lock"] fileSystemRepresentation], O_CREAT | O_RDWR, 0600);
    if (lock < 0 || flock(lock, LOCK_EX | LOCK_NB) != 0) { fputs("Display helper already owns the lease\n", stderr); return 3; }
    NSData *old = [NSData dataWithContentsOfFile:journal];
    NSDictionary *recovery = old ? [NSJSONSerialization JSONObjectWithData:old options:0 error:nil] : nil;
    if (recovery[@"original"] && !restore(recovery[@"original"])) {
        fputs("Previous display recovery failed; refusing a new display\n", stderr); return 4;
    }
    if (recovery[@"original"]) tick(.5);
    NSArray *original = snapshot();
    NSDictionary *state = @{@"original":original, @"pid":@(getpid()), @"width":@(width), @"height":@(height)};
    if (![[NSJSONSerialization dataWithJSONObject:state options:0 error:nil] writeToFile:journal atomically:YES]) return 4;
    signal(SIGTERM, stopSignal); signal(SIGINT, stopSignal); signal(SIGHUP, stopSignal);
    Class descriptorClass = NSClassFromString(@"CGVirtualDisplayDescriptor");
    Class displayClass = NSClassFromString(@"CGVirtualDisplay");
    Class settingsClass = NSClassFromString(@"CGVirtualDisplaySettings");
    Class modeClass = NSClassFromString(@"CGVirtualDisplayMode");
    RDDisplay *display = nil; BOOL ready = NO, settingsApplied = NO;
    CGError configurationResult = kCGErrorFailure;
    if (descriptorClass && displayClass && settingsClass && modeClass) {
        RDDescriptor *descriptor = [[descriptorClass alloc] init];
        descriptor.queue = dispatch_get_main_queue(); descriptor.name = @"Remote Desktop (temporary)";
        descriptor.maxPixelsWide = width; descriptor.maxPixelsHigh = height;
        descriptor.vendorID = 0x5244; descriptor.productID = 0x1001;
        // WindowServer remembers modes by display identity. A different shape
        // must not inherit an old virtual monitor's cached selected resolution.
        descriptor.serialNum = ((unsigned int)width << 16) | (unsigned int)height;
        descriptor.sizeInMillimeters = CGSizeMake(width * .22, height * .22);
        display = [[displayClass alloc] initWithDescriptor:descriptor];
        RDSettings *settings = [[settingsClass alloc] init]; settings.hiDPI = 0;
        settings.modes = @[[[modeClass alloc] initWithWidth:width height:height refreshRate:60]];
        settingsApplied = display && [display applySettings:settings];
        if (settingsApplied) {
            for (int i = 0; i < 50 && (!CGDisplayIsOnline(display.displayID) || !CGDisplayPixelsWide(display.displayID)); i++)
                tick(.1);
            CGDisplayConfigRef config;
            if (CGBeginDisplayConfiguration(&config) == 0) {
                BOOL ok = CGConfigureDisplayOrigin(config, display.displayID, 0, 0) == 0;
                NSArray *modes = CFBridgingRelease(CGDisplayCopyAllDisplayModes(display.displayID, NULL));
                for (id item in modes) {
                    CGDisplayModeRef mode = (__bridge CGDisplayModeRef)item;
                    if (CGDisplayModeGetWidth(mode) == width && CGDisplayModeGetHeight(mode) == height) {
                        ok &= CGConfigureDisplayWithDisplayMode(config, display.displayID, mode, NULL) == 0; break;
                    }
                }
                // Mirror the existing desktop onto the new source so windows reflow,
                // rather than leaving the remote viewer on an empty extended screen.
                for (NSDictionary *row in original)
                    if ([row[@"main"] boolValue]) ok &= CGConfigureDisplayMirrorOfDisplay(config, [row[@"id"] unsignedIntValue], display.displayID) == 0;
                if (ok) { configurationResult = CGCompleteDisplayConfiguration(config, kCGConfigureForAppOnly); ready = configurationResult == 0; }
                else CGCancelDisplayConfiguration(config);
            }
        }
    }
    for (int i = 0; ready && i < 30 && (CGMainDisplayID() != display.displayID || CGDisplayPixelsWide(display.displayID) != width || CGDisplayPixelsHigh(display.displayID) != height); i++)
        tick(.1);
    ready = ready && CGMainDisplayID() == display.displayID
        && CGDisplayPixelsWide(display.displayID) == width && CGDisplayPixelsHigh(display.displayID) == height;
    if (ready) tick(.6);
    if (ready) output(@{@"ready":@YES, @"displayID":@(display.displayID), @"width":@(width), @"height":@(height), @"displays":snapshot()});
    else output(@{@"ready":@NO, @"message":@"Virtual display could not become the main desktop",
        @"displayID":@(display ? display.displayID : 0), @"mainDisplayID":@(CGMainDisplayID()),
        @"settingsApplied":@(settingsApplied), @"configurationResult":@(configurationResult),
        @"actualWidth":@(display ? CGDisplayPixelsWide(display.displayID) : 0),
        @"actualHeight":@(display ? CGDisplayPixelsHigh(display.displayID) : 0)});
    double deadline = CFAbsoluteTimeGetCurrent() + 15;
    while (ready && !stopping && CFAbsoluteTimeGetCurrent() < deadline) {
        tick(.05);
        fd_set set; FD_ZERO(&set); FD_SET(STDIN_FILENO, &set); struct timeval wait = {0, 0};
        if (select(STDIN_FILENO + 1, &set, NULL, NULL, &wait) > 0) {
            char bytes[256]; ssize_t count = read(STDIN_FILENO, bytes, sizeof(bytes));
            if (count <= 0 || memmem(bytes, count, "stop", 4)) break;
            deadline = CFAbsoluteTimeGetCurrent() + 15;
        }
    }
    BOOL restored = restore(original);
    display = nil; // WindowServer removes the process-owned virtual monitor.
    tick(.4);
    if (restored) [[NSFileManager defaultManager] removeItemAtPath:journal error:nil];
    output(@{@"restored":@(restored), @"displays":snapshot()});
    close(lock); return ready && restored ? 0 : 5;
} }
