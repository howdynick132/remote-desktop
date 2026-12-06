// Built with the Windows .NET Framework compiler. No third-party dependencies.
// Temporary SetDisplayConfig changes never include SDC_SAVE_TO_DATABASE.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Text;
using System.Web.Script.Serialization;

public class DisplayState {
    public string id, name, friendly;
    public int width, height, x, y;
    public int targetWidth,targetHeight;
    public int gpuScaling;
    public uint refreshNumerator, refreshDenominator;
    public uint rotation, scaling;
    public bool primary;
}
public class Snapshot {
    public int schema = 1;
    public string paths, modes;
    public uint pathCount, modeCount;
    public double bootTime;
    public int gameWidth, gameHeight;
    public List<DisplayState> displays = new List<DisplayState>();
}
// NVIDIA may report identity in CCD after its private GPU scaler has already
// transformed the source. Read the documented NVAPI mode, never change a GPU
// preference or persist driver configuration. Absent/non-NVIDIA is harmless.
public static class NvidiaScaling {
    [StructLayout(LayoutKind.Sequential)] struct PathInfo {public uint version,source,count;public IntPtr targets,mode;}
    [StructLayout(LayoutKind.Sequential)] struct TargetInfo {public uint display;public IntPtr details;}
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int Initialize();
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int GetConfig(ref uint count,IntPtr paths);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int GetDisplay([MarshalAs(UnmanagedType.LPStr)] string name,out uint id);
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("nvapi64.dll",EntryPoint="nvapi_QueryInterface",CallingConvention=CallingConvention.Cdecl)] static extern IntPtr Query(uint id);
    static T Function<T>(uint id) where T:class {var pointer=Query(id);return pointer==IntPtr.Zero?null:Marshal.GetDelegateForFunctionPointer(pointer,typeof(T)) as T;}
    public static int Read(string name,int width,int height) {
        if(IntPtr.Size!=8)return 0;
        var memory=new List<IntPtr>();
        try {
            var init=Function<Initialize>(0x0150e828);var get=Function<GetConfig>(0x11abccf8);var display=Function<GetDisplay>(0xae457190);
            uint id,count=0;
            if(init==null || get==null || display==null || init()!=0 || display(name,out id)!=0 || get(ref count,IntPtr.Zero)!=0 || count==0 || count>16)return 0;
            int size=Marshal.SizeOf(typeof(PathInfo)),tsize=Marshal.SizeOf(typeof(TargetInfo));
            IntPtr paths=Marshal.AllocHGlobal((int)count*size);memory.Add(paths);
            for(int i=0;i<count;i++)Marshal.StructureToPtr(new PathInfo {version=(uint)size|0x10000},IntPtr.Add(paths,i*size),false);
            if(get(ref count,paths)!=0)return 0;
            for(int i=0;i<count;i++) {
                IntPtr address=IntPtr.Add(paths,i*size);
                var path=(PathInfo)Marshal.PtrToStructure(address,typeof(PathInfo));
                if(path.count==0 || path.count>16)return 0;
                path.targets=Marshal.AllocHGlobal((int)path.count*tsize);memory.Add(path.targets);
                path.mode=Marshal.AllocHGlobal(32);memory.Add(path.mode);Marshal.Copy(new byte[32],0,path.mode,32);
                for(int j=0;j<path.count;j++) {
                    IntPtr details=Marshal.AllocHGlobal(128);memory.Add(details);Marshal.Copy(new byte[128],0,details,128);Marshal.WriteInt32(details,0,128|0x10000);
                    Marshal.StructureToPtr(new TargetInfo {details=details},IntPtr.Add(path.targets,j*tsize),false);
                }
                Marshal.StructureToPtr(path,address,false);
            }
            if(get(ref count,paths)!=0)return 0;
            for(int i=0;i<count;i++) {
                var path=(PathInfo)Marshal.PtrToStructure(IntPtr.Add(paths,i*size),typeof(PathInfo));
                if(Marshal.ReadInt32(path.mode)!=width || Marshal.ReadInt32(path.mode,4)!=height)continue;
                for(int j=0;j<path.count;j++) {
                    var target=(TargetInfo)Marshal.PtrToStructure(IntPtr.Add(path.targets,j*tsize),typeof(TargetInfo));
                    if(target.display==id)return Marshal.ReadInt32(target.details,8);
                }
            }
        }catch(DllNotFoundException){}catch(EntryPointNotFoundException){}catch(BadImageFormatException){}
        finally {foreach(var pointer in memory)Marshal.FreeHGlobal(pointer);}
        return 0;
    }
}
// Two consecutive samples avoid display-mode flapping during focus transitions.
// Unknown foreground state preserves the last choice, not an arbitrary reset.
public class FullscreenModeSelection {
    public bool game;
    bool candidate;
    int samples;
    long fullscreenWindow;
    public long Window {get{return fullscreenWindow;}}
    public bool Observe(bool? fullscreen,long window=0,bool ownerAlive=false) {
        // Focus is not a game lifetime. Task View, Alt-Tab, overlays and browser
        // chrome must not switch the physical display beneath a running game.
        if(game && ownerAlive) {samples=0;return true;}
        // A mode switch may momentarily resize the same fullscreen window.
        // Retain its mode through menus until focus leaves that window.
        if(game && window!=0 && window==fullscreenWindow) fullscreen=true;
        if(!fullscreen.HasValue) {samples=0;return game;}
        if(fullscreen.Value!=candidate) {candidate=fullscreen.Value;samples=0;}
        if(++samples>=2) {
            game=candidate;
            fullscreenWindow=game?window:0;
        }
        return game;
    }
}
public class DisplayBridge {
    const uint QUERY_ACTIVE = 2, APPLY = 0x80, VALIDATE = 0x40, SUPPLIED = 0x20, ALLOW = 0x400;
    static JavaScriptSerializer json = new JavaScriptSerializer();
    [DllImport("user32.dll")] static extern int GetDisplayConfigBufferSizes(uint flags, out uint paths, out uint modes);
    [DllImport("user32.dll")] static extern int QueryDisplayConfig(uint flags, ref uint paths, IntPtr pathData, ref uint modes, IntPtr modeData, IntPtr topology);
    [DllImport("user32.dll")] static extern int SetDisplayConfig(uint paths, IntPtr pathData, uint modes, IntPtr modeData, uint flags);
    [DllImport("user32.dll")] static extern int DisplayConfigGetDeviceInfo(IntPtr packet);
    [DllImport("user32.dll", SetLastError=true)] static extern IntPtr OpenInputDesktop(uint flags,bool inherit,uint access);
    [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr desktop);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern bool GetUserObjectInformationW(IntPtr obj,int index,StringBuilder text,uint size,out uint needed);
    [DllImport("kernel32.dll")] static extern uint WTSGetActiveConsoleSessionId();
    [DllImport("wtsapi32.dll", CharSet=CharSet.Unicode)] static extern bool WTSQuerySessionInformation(IntPtr server, uint session, int kind, out IntPtr buffer, out uint bytes);
    [DllImport("wtsapi32.dll")] static extern void WTSFreeMemory(IntPtr buffer);
    [DllImport("kernel32.dll", SetLastError=true)] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr handle, uint timeout);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr process,out uint code);
    [DllImport("kernel32.dll")] static extern ulong GetTickCount64();
    [StructLayout(LayoutKind.Sequential)] struct Rect {public int left,top,right,bottom;}
    [StructLayout(LayoutKind.Sequential)] struct Point {public int x,y;}
    [StructLayout(LayoutKind.Sequential)] struct MonitorInfo {public int size;public Rect monitor,work;public uint flags;}
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern IntPtr GetShellWindow();
    [DllImport("user32.dll")] static extern IntPtr GetDesktopWindow();
    [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr window,out Rect rect);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr window,out Rect rect);
    [DllImport("user32.dll")] static extern bool ClientToScreen(IntPtr window,ref Point point);
    [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr window,uint flags);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern bool GetMonitorInfoW(IntPtr monitor,ref MonitorInfo info);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetClassNameW(IntPtr window,StringBuilder name,int count);
    [DllImport("user32.dll")] static extern int GetWindowLongW(IntPtr window,int index);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] static extern bool IsWindow(IntPtr window);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window,out uint process);
    [StructLayout(LayoutKind.Sequential)] struct KeyInput {public ushort key,scan;public uint flags,time;public UIntPtr extra;}
    [StructLayout(LayoutKind.Sequential)] struct MouseInput {public int x,y;public uint data,flags,time;public UIntPtr extra;}
    [StructLayout(LayoutKind.Explicit)] struct InputUnion {[FieldOffset(0)] public KeyInput key;[FieldOffset(0)] public MouseInput mouse;}
    [StructLayout(LayoutKind.Sequential)] struct Input {public uint type;public InputUnion data;}
    [DllImport("user32.dll",SetLastError=true)] static extern uint SendInput(uint count,Input[] inputs,int size);
    public static void TaskView() {
        if(!DefaultDesktop() || Process.GetCurrentProcess().SessionId!=(int)WTSGetActiveConsoleSessionId())
            throw new Exception("Task View requires the active unlocked console");
        var keys=new List<Input>();
        // Clear modifiers before the shell shortcut, including a lost remote
        // key-up. All injected downs have a matching up in the same OS batch.
        foreach(ushort key in new ushort[]{0x10,0x11,0x12,0xA0,0xA1,0xA2,0xA3,0xA4,0xA5,0x5B,0x5C})
            keys.Add(new Input {type=1,data=new InputUnion {key=new KeyInput {key=key,flags=2}}});
        foreach(ushort key in new ushort[]{0x5B,9})
            keys.Add(new Input {type=1,data=new InputUnion {key=new KeyInput {key=key}}});
        foreach(ushort key in new ushort[]{9,0x5B})
            keys.Add(new Input {type=1,data=new InputUnion {key=new KeyInput {key=key,flags=2}}});
        if(SendInput((uint)keys.Count,keys.ToArray(),Marshal.SizeOf(typeof(Input)))!=keys.Count)
            throw new Exception("Windows rejected Task View input");
    }

    public static bool IsFullscreenArea(int left,int top,int right,int bottom,int ml,int mt,int mr,int mb,bool shell) {
        return !shell && right>left && bottom>top && left<=ml+2 && top<=mt+2 && right>=mr-2 && bottom>=mb-2;
    }
    public static bool IsGameWindowClass(string name) {
        // Engine-owned windows may retain WS_CAPTION even with custom/hidden
        // chrome. Do not grant that exception to ordinary captioned apps.
        return name=="UnrealWindow" || name=="UnityWndClass";
    }
    public static bool WindowRequestsGameMode(int width,int height,int monitorWidth,int monitorHeight,
            int wantedWidth,int wantedHeight,bool coversOutput,bool caption,bool gameClass) {
        if(wantedWidth<=0 || wantedHeight<=0 || monitorWidth<=0 || monitorHeight<=0
                || !coversOutput || (caption && !gameClass))return false;
        if(width<=monitorWidth+2 && height<=monitorHeight+2)return false;
        // A windowed/borderless game may reserve taskbar/chrome height, e.g.
        // Fortnite's 2560x1380. One requested axis plus coverage of the current
        // output is enough; demanding BOTH native axes misses this startup.
        return (width>=wantedWidth-2 && height>=monitorHeight-2)
            || (height>=wantedHeight-2 && width>=monitorWidth-2);
    }
    static bool? ForegroundFullscreen(out long identity,int wantedWidth,int wantedHeight,out bool requestsMode) {
        requestsMode=false;
        var window=GetForegroundWindow();
        identity=window.ToInt64();
        if(window==IntPtr.Zero) return null;
        var name=new StringBuilder(128);GetClassNameW(window,name,name.Capacity);
        bool shell=window==GetShellWindow() || window==GetDesktopWindow()
            || name.ToString()=="Progman" || name.ToString()=="WorkerW"
            || name.ToString()=="Shell_TrayWnd" || name.ToString()=="Shell_SecondaryTrayWnd";
        if(shell) return false;
        // Custom-chrome maximized apps can include their title bar in the
        // client rectangle. A normal caption is not fullscreen game mode.
        bool caption=(GetWindowLongW(window,-16)&0x00C00000)!=0;
        Rect client;var origin=new Point();
        var info=new MonitorInfo {size=Marshal.SizeOf(typeof(MonitorInfo))};
        if(!GetClientRect(window,out client) || !ClientToScreen(window,ref origin)
                || !GetMonitorInfoW(MonitorFromWindow(window,2),ref info)) return null;
        bool fullscreen=IsFullscreenArea(origin.x,origin.y,origin.x+client.right,origin.y+client.bottom,
            info.monitor.left,info.monitor.top,info.monitor.right,info.monitor.bottom,false);
        bool coversOutput=fullscreen;
        bool gameClass=IsGameWindowClass(name.ToString());
        Rect frame;
        if(caption && gameClass && GetWindowRect(window,out frame))
            coversOutput=IsFullscreenArea(frame.left,frame.top,frame.right,frame.bottom,
                info.monitor.left,info.monitor.top,info.monitor.right,info.monitor.bottom,false);
        requestsMode=WindowRequestsGameMode(client.right,client.bottom,
            info.monitor.right-info.monitor.left,info.monitor.bottom-info.monitor.top,
            wantedWidth,wantedHeight,coversOutput,caption,gameClass);
        return !caption && fullscreen;
    }

    static byte[] Copy(IntPtr p, int count) { var b = new byte[count]; Marshal.Copy(p,b,0,count); return b; }
    static uint U(byte[] b, int offset) { return BitConverter.ToUInt32(b,offset); }
    static void Put(byte[] b, int offset, uint value) { Buffer.BlockCopy(BitConverter.GetBytes(value),0,b,offset,4); }
    static string Device(byte[] paths, int offset, uint type, int size, int textOffset, int characters) {
        IntPtr p = Marshal.AllocHGlobal(size);
        try {
            Marshal.Copy(new byte[size],0,p,size);
            Marshal.WriteInt32(p,0,(int)type); Marshal.WriteInt32(p,4,size);
            Marshal.Copy(paths,offset,IntPtr.Add(p,8),12);
            int code=DisplayConfigGetDeviceInfo(p);
            if(code!=0) throw new Exception("DisplayConfigGetDeviceInfo: "+code);
            return Marshal.PtrToStringUni(IntPtr.Add(p,textOffset),characters).TrimEnd('\0');
        } finally { Marshal.FreeHGlobal(p); }
    }
    public static Snapshot Capture() {
        for(int attempt=0;attempt<8;attempt++) {
            uint pc,mc; int code=GetDisplayConfigBufferSizes(QUERY_ACTIVE,out pc,out mc);
            if(code!=0) throw new Exception("Display snapshot unavailable: "+code);
            IntPtr pp=Marshal.AllocHGlobal((int)pc*72), mp=Marshal.AllocHGlobal((int)mc*64);
            try {
                // QueryDisplayConfig need not initialize unused union padding.
                // Do not serialize unrelated native heap bytes into journals.
                Marshal.Copy(new byte[(int)pc*72],0,pp,(int)pc*72);
                Marshal.Copy(new byte[(int)mc*64],0,mp,(int)mc*64);
                code=QueryDisplayConfig(QUERY_ACTIVE,ref pc,pp,ref mc,mp,IntPtr.Zero);
                if(code==122) continue;
                if(code!=0) throw new Exception("QueryDisplayConfig: "+code);
                var paths=Copy(pp,(int)pc*72); var modes=Copy(mp,(int)mc*64);
                var s=new Snapshot { paths=Convert.ToBase64String(paths),modes=Convert.ToBase64String(modes),pathCount=pc,modeCount=mc,
                    bootTime=(DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds-GetTickCount64()/1000.0 };
                for(int i=0;i<pc;i++) {
                    int p=i*72; int mode=(int)U(paths,p+12)*64;
                    if(mode<0 || mode+36>modes.Length) throw new Exception("Missing source mode");
                    string name=Device(paths,p,1,84,20,32);
                    var d=new DisplayState { id=U(paths,p+20)+":"+U(paths,p+24)+"/"+U(paths,p+28),name=name,
                        friendly=Device(paths,p+20,2,420,36,64),
                        width=(int)U(modes,mode+16),height=(int)U(modes,mode+20),
                        x=BitConverter.ToInt32(modes,mode+28),y=BitConverter.ToInt32(modes,mode+32),
                        refreshNumerator=U(paths,p+48),refreshDenominator=U(paths,p+52) };
                    d.rotation=U(paths,p+40); d.scaling=U(paths,p+44);
                    uint targetMode=U(paths,p+32);
                    if(targetMode<mc) {
                        d.targetWidth=(int)U(modes,(int)targetMode*64+40);
                        d.targetHeight=(int)U(modes,(int)targetMode*64+44);
                    }
                    if(d.targetWidth>0 && (d.width!=d.targetWidth || d.height!=d.targetHeight)
                            && d.scaling!=3 && d.scaling!=4)
                        d.gpuScaling=NvidiaScaling.Read(d.name,d.width,d.height);
                    d.primary=d.x==0 && d.y==0;
                    s.displays.Add(d);
                }
                return s;
            } finally { Marshal.FreeHGlobal(pp); Marshal.FreeHGlobal(mp); }
        }
        throw new Exception("Display topology kept changing during snapshot");
    }
    static void Set(byte[] paths,uint pc,byte[] modes,uint mc,uint flags) {
        IntPtr pp=Marshal.AllocHGlobal(paths.Length),mp=Marshal.AllocHGlobal(modes.Length);
        try {
            Marshal.Copy(paths,0,pp,paths.Length); Marshal.Copy(modes,0,mp,modes.Length);
            int code=SetDisplayConfig(pc,pp,mc,mp,flags);
            if(code!=0) throw new Exception("SetDisplayConfig: "+code);
        } finally { Marshal.FreeHGlobal(pp); Marshal.FreeHGlobal(mp); }
    }
    static double Rate(DisplayState d) { return (double)d.refreshNumerator/Math.Max(1,d.refreshDenominator); }
    public static bool FillsOutput(DisplayState d) {
        // Older snapshots have no target dimensions. Current captures always
        // validate the source/scan-out relationship, not just the source size.
        return d.targetWidth==0 || d.targetHeight==0
            || (d.width==d.targetWidth && d.height==d.targetHeight)
            || d.scaling==3 || d.scaling==4
            || d.gpuScaling==1 || d.gpuScaling==2 || d.gpuScaling==5 || d.gpuScaling==6;
    }
    public static bool GameProfileRequested(bool fullscreen,bool windowRequests,Snapshot actual,int width,int height) {
        return windowRequests || (fullscreen && actual.displays.Count==1
            && actual.displays[0].width>=width && actual.displays[0].height>=height);
    }
    public static bool Equivalent(Snapshot a,Snapshot b) {
        if(a.displays.Count!=b.displays.Count) return false;
        foreach(var x in a.displays) {
            var y=b.displays.Find(d=>d.id==x.id);
            if(y==null || x.width!=y.width || x.height!=y.height || x.x!=y.x || x.y!=y.y || Math.Abs(Rate(x)-Rate(y))>0.02
                || (x.rotation!=0 && x.rotation!=y.rotation) || (x.scaling!=0 && x.scaling!=y.scaling)
                || (x.gpuScaling!=0 && y.gpuScaling!=0 && !FillsOutput(y))) return false;
        }
        return true;
    }
    // Delegates keep the mode-maintenance policy testable without changing a
    // physical display. Identical modes do not call SetDisplayConfig at all.
    public static bool MaintainMode(Snapshot expected,Func<Snapshot> capture,Action<Snapshot> restore,Func<bool> active) {
        if(!active()) return false;
        var actual=capture();
        if(Equivalent(expected,actual) || !active()) return false;
        restore(expected);
        return true;
    }
    public static void Restore(Snapshot snapshot) {
        double currentBoot=(DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds-GetTickCount64()/1000.0;
        if(snapshot.bootTime!=0 && Math.Abs(currentBoot-snapshot.bootTime)>5) {
            // Adapter LUIDs are boot-specific. Our changes were never persisted,
            // so after reboot use Windows' persistent topology database, not
            // invalid adapter handles from a previous boot.
            int code=SetDisplayConfig(0,IntPtr.Zero,0,IntPtr.Zero,APPLY|0x0f);
            if(code!=0) throw new Exception("Persistent post-reboot topology restore: "+code);
            Thread.Sleep(600);
            var actual=Capture();
            if(snapshot.displays.Count!=actual.displays.Count) throw new Exception("Post-reboot display count mismatch");
            foreach(var old in snapshot.displays) {
                var found=actual.displays.Find(d=>d.name==old.name && d.friendly==old.friendly);
                if(found==null || found.width!=old.width || found.height!=old.height || found.x!=old.x || found.y!=old.y
                    || found.rotation!=old.rotation || Math.Abs(Rate(found)-Rate(old))>0.02)
                    throw new Exception("Post-reboot display read-back mismatch; snapshot retained");
            }
            return;
        }
        // Guard and worker both verify restoration. Do not apply twice (which
        // causes a second visible mode-set/black frame even at the same size).
        if(Equivalent(snapshot,Capture())) return;
        var p=Convert.FromBase64String(snapshot.paths); var m=Convert.FromBase64String(snapshot.modes);
        try { Set(p,snapshot.pathCount,m,snapshot.modeCount,APPLY|SUPPLIED|0x100); }
        catch { Set(p,snapshot.pathCount,m,snapshot.modeCount,APPLY|SUPPLIED|ALLOW|0x100); }
        Thread.Sleep(600);
        if(!Equivalent(snapshot,Capture())) throw new Exception("Restored display read-back does not match snapshot");
    }
    public static Snapshot Apply(Snapshot snapshot,int width,int height) {
        if(Process.GetCurrentProcess().SessionId!=(int)WTSGetActiveConsoleSessionId()) throw new Exception("Display worker must run in the interactive console session");
        int primary=snapshot.displays.FindIndex(d=>d.primary);
        if(primary<0) throw new Exception("No primary display");
        var current=Capture();
        if(current.displays.Count==1 && current.displays[0].id==snapshot.displays[primary].id
                && current.displays[0].width==width && current.displays[0].height==height
                && Math.Abs(Rate(current.displays[0])-Rate(snapshot.displays[primary]))<0.02
                && FillsOutput(current.displays[0])) return current;
        var all=Convert.FromBase64String(snapshot.paths); var p=new byte[72];
        Buffer.BlockCopy(all,primary*72,p,0,72);
        var m=Convert.FromBase64String(snapshot.modes);
        int source=(int)U(p,12)*64;
        Put(m,source+16,(uint)width); Put(m,source+20,(uint)height);
        // Ask the driver for a target timing at the unchanged rational refresh.
        Put(p,32,0xffffffff);
        // Identity scaling inherited from a native-resolution snapshot may
        // put a smaller source at the top-left of the native scan-out surface.
        // Request aspect-preserving full-screen scaling, never save to database.
        Put(p,44,4); // DISPLAYCONFIG_SCALING_ASPECTRATIOCENTEREDMAX
        Set(p,1,m,snapshot.modeCount,VALIDATE|SUPPLIED|ALLOW);
        try {
            Set(p,1,m,snapshot.modeCount,APPLY|SUPPLIED|ALLOW|0x100);
            Thread.Sleep(700);
            var actual=Capture(); var target=actual.displays.Find(d=>d.id==snapshot.displays[primary].id);
            if(actual.displays.Count!=1 || target==null || target.width!=width || target.height!=height || Math.Abs(Rate(target)-Rate(snapshot.displays[primary]))>0.02)
                throw new Exception("Requested single-screen resolution would change refresh rate or did not apply");
            if(!FillsOutput(target)) throw new Exception("Driver did not apply full-output GPU scaling; refusing a cropped stream");
            return actual;
        } catch { Restore(snapshot); throw; }
    }
    public static object Session() {
        uint session=WTSGetActiveConsoleSessionId(),bytes; IntPtr p;
        string user=""; bool unlocked=false;
        if(session!=0xffffffff && WTSQuerySessionInformation(IntPtr.Zero,session,5,out p,out bytes)) {
            try { user=Marshal.PtrToStringUni(p)??""; } finally { WTSFreeMemory(p); }
        }
        if(session!=0xffffffff && WTSQuerySessionInformation(IntPtr.Zero,session,25,out p,out bytes)) {
            try { unlocked=bytes>=20 && Marshal.ReadInt32(p)==1 && Marshal.ReadInt32(p,16)==1; } finally { WTSFreeMemory(p); }
        }
        string desktopName="unavailable";
        IntPtr desktop=OpenInputDesktop(0,false,1); // Read objects only; no switching/input.
        if(desktop!=IntPtr.Zero) {
            try {
                var name=new StringBuilder(256); uint needed;
                if(GetUserObjectInformationW(desktop,2,name,512,out needed)) desktopName=name.ToString();
            } finally {CloseDesktop(desktop);}
        }
        // Session lock flags alone do not identify UAC's protected desktop.
        unlocked=unlocked && String.Equals(desktopName,"Default",StringComparison.OrdinalIgnoreCase);
        return new {session_id=session,user=user,unlocked=unlocked,input_desktop=desktopName,worker_session=Process.GetCurrentProcess().SessionId};
    }
    static bool LeaseAlive(IntPtr handle,string heartbeat,int leaseSeconds) {
        return WaitForSingleObject(handle,0)==258 && File.Exists(heartbeat)
            && (DateTime.UtcNow-File.GetLastWriteTimeUtc(heartbeat)).TotalSeconds<leaseSeconds;
    }
    static bool DefaultDesktop() {
        IntPtr desktop=OpenInputDesktop(0,false,1);
        if(desktop==IntPtr.Zero) return false;
        try {
            var name=new StringBuilder(256); uint needed;
            return GetUserObjectInformationW(desktop,2,name,512,out needed)
                && String.Equals(name.ToString(),"Default",StringComparison.OrdinalIgnoreCase);
        } finally { CloseDesktop(desktop); }
    }
    static void Guard(string snapshotPath,string heartbeat,string ready,string result,int owner,int leaseSeconds,string expectedPath) {
        var snapshot=json.Deserialize<Snapshot>(File.ReadAllText(snapshotPath));
        IntPtr handle=OpenProcess(0x100000,false,owner); // SYNCHRONIZE; retain, avoiding PID reuse.
        IntPtr gameHandle=IntPtr.Zero;
        bool gameQueryOnly=false;
        if(handle==IntPtr.Zero) throw new Exception("Cannot retain owner process handle: "+Marshal.GetLastWin32Error());
        try {
            File.WriteAllText(ready,"armed");
            Snapshot expected=null;
            Snapshot gameExpected=null;
            var selection=new FullscreenModeSelection();
            uint gameProcess=0;
            DateTime retryAt=DateTime.MinValue;
            DateTime mismatchSince=DateTime.MinValue;
            string previousStatus=null;
            string previousMode=null;
            while(WaitForSingleObject(handle,500)==258 && LeaseAlive(handle,heartbeat,leaseSeconds)) {
                if(expectedPath==null || !File.Exists(expectedPath) || !DefaultDesktop() || DateTime.UtcNow<retryAt) continue;
                string status=null;
                try {
                    if(expected==null) expected=json.Deserialize<Snapshot>(File.ReadAllText(expectedPath));
                    Func<bool> active=()=>LeaseAlive(handle,heartbeat,leaseSeconds) && File.Exists(expectedPath) && DefaultDesktop();
                    var actual=Capture();
                    var mode=json.Serialize(new {displays=actual.displays});
                    if(mode!=previousMode) {
                        try {File.WriteAllText(expectedPath+".current",mode);previousMode=mode;}catch(IOException){}
                    }
                    bool game=false;
                    if(expected.gameWidth>0 && expected.gameHeight>0) {
                        long foreground;
                        bool windowRequests;
                        var fullscreen=ForegroundFullscreen(out foreground,expected.gameWidth,expected.gameHeight,out windowRequests);
                        uint process;
                        var window=new IntPtr(selection.Window);
                        uint exitCode;
                        bool alive=selection.game && (gameHandle!=IntPtr.Zero?
                            (gameQueryOnly?GetExitCodeProcess(gameHandle,out exitCode) && exitCode==259:WaitForSingleObject(gameHandle,0)==258)
                            :selection.Window!=0 && IsWindow(window)
                             && GetWindowThreadProcessId(window,out process)!=0 && process==gameProcess);
                        bool requests=GameProfileRequested(fullscreen==true,windowRequests,actual,expected.gameWidth,expected.gameHeight);
                        game=selection.Observe(fullscreen.HasValue?(bool?)requests:null,foreground,alive);
                        // Never undo a game's requested mode during debounce.
                        if(requests && !game)continue;
                        if(game && !alive) {
                            if(gameHandle!=IntPtr.Zero){CloseHandle(gameHandle);gameHandle=IntPtr.Zero;}
                            if(GetWindowThreadProcessId(new IntPtr(selection.Window),out gameProcess)!=0) {
                                gameQueryOnly=false;
                                gameHandle=OpenProcess(0x100000,false,(int)gameProcess);
                                if(gameHandle==IntPtr.Zero){gameHandle=OpenProcess(0x1000,false,(int)gameProcess);gameQueryOnly=true;}
                            }
                        }
                    }
                    if(game && gameExpected==null && active()) {
                        var d=actual.displays.Count==1?actual.displays[0]:null;
                        gameExpected=d!=null && d.width==expected.gameWidth && d.height==expected.gameHeight
                            && Math.Abs(Rate(d)-Rate(expected.displays[0]))<0.02 && FillsOutput(d)
                            ?actual:Apply(expected,expected.gameWidth,expected.gameHeight);
                        status="Fullscreen game display mode active";
                    } else {
                        // An ordinary fullscreen app at 1080p must not be
                        // forced to 1440p. Let real mode-change notifications
                        // settle before deciding that a mode actually drifted.
                        var desired=game?gameExpected:expected;
                        if(Equivalent(desired,actual))mismatchSince=DateTime.MinValue;
                        else if(!game) {
                            if(mismatchSince==DateTime.MinValue)mismatchSince=DateTime.UtcNow;
                            if((DateTime.UtcNow-mismatchSince).TotalSeconds<2)continue;
                        }
                        if(MaintainMode(desired,()=>actual,Restore,active))
                            status=game?"Fullscreen game display mode restored":"Enlarged desktop display mode restored";
                    }
                } catch(Exception e) {
                    // Exclusive-fullscreen/driver transitions can be temporary.
                    // Avoid tight retries, retain recovery, and never persist modes.
                    status="Stream display mode pending: "+e.Message;
                    retryAt=DateTime.UtcNow.AddSeconds(2);
                }
                if(status!=null && status!=previousStatus) {
                    try { File.WriteAllText(expectedPath+".status",status); previousStatus=status; }
                    catch(IOException) {} // Diagnostics must never disable recovery.
                }
            }
            for(int attempt=0;attempt<20;attempt++) {
                try { Restore(snapshot); File.WriteAllText(result,"restored"); return; }
                catch(Exception e) { File.WriteAllText(result,"restore-pending: "+e.Message); Thread.Sleep(1000); }
            }
            throw new Exception("Automatic display restoration failed; snapshot retained");
        } finally { if(gameHandle!=IntPtr.Zero)CloseHandle(gameHandle);CloseHandle(handle); }
    }
    public static int Main(string[] args) {
        try {
            SetProcessDPIAware(); // Only this helper; never changes Windows DPI settings.
            if(args[0]=="snapshot") Console.WriteLine(json.Serialize(Capture()));
            else if(args[0]=="foreground") {
                var window=GetForegroundWindow();var name=new StringBuilder(128);GetClassNameW(window,name,name.Capacity);
                Rect rect;GetClientRect(window,out rect);
                Console.WriteLine(json.Serialize(new {window=window.ToInt64(),windowClass=name.ToString(),width=rect.right-rect.left,height=rect.bottom-rect.top}));
            }
            else if(args[0]=="session") Console.WriteLine(json.Serialize(Session()));
            else if(args[0]=="restore") { Restore(json.Deserialize<Snapshot>(File.ReadAllText(args[1]))); Console.WriteLine("{\"restored\":true}"); }
            else if(args[0]=="apply") Console.WriteLine(json.Serialize(Apply(json.Deserialize<Snapshot>(File.ReadAllText(args[1])),int.Parse(args[2]),int.Parse(args[3]))));
            else if(args[0]=="task-view") {TaskView();Console.WriteLine("{\"sent\":true}");}
            else if(args[0]=="guard") Guard(args[1],args[2],args[3],args[4],int.Parse(args[5]),int.Parse(args[6]),args.Length>7?args[7]:null);
            else throw new Exception("Unknown display operation");
            return 0;
        } catch(Exception e) { Console.Error.WriteLine(e.Message); return 1; }
    }
}
