#include <png.h>
#include <rfb/rfbclient.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static char fixture_password[64];
static int updated;

static void quiet(const char *message, ...) {
    (void)message;
}

static rfbCredential *test_user(rfbClient *client, int kind) {
    (void)client;
    if (kind != rfbCredentialTypeUser) return NULL;
    rfbCredential *credential = calloc(1, sizeof(*credential));
    if (!credential) return NULL;
    credential->userCredential.username = strdup("rdcursorqa");
    credential->userCredential.password = strdup(fixture_password);
    if (!credential->userCredential.username || !credential->userCredential.password) {
        free(credential->userCredential.username);
        free(credential->userCredential.password);
        free(credential);
        return NULL;
    }
    return credential;
}

static rfbBool allocate_frame(rfbClient *client) {
    if (client->width < 1 || client->height < 1 ||
        client->width > 4096 || client->height > 4096) return FALSE;
    free(client->frameBuffer);
    client->frameBuffer = calloc((size_t)client->width * client->height, 4);
    return client->frameBuffer != NULL;
}

static void finished_frame(rfbClient *client) {
    (void)client;
    updated = 1;
}

static int write_frame(rfbClient *client, const char *path) {
    if (client->format.bitsPerPixel != 32 ||
        client->format.redMax != 255 || client->format.greenMax != 255 ||
        client->format.blueMax != 255) return 0;
    updated = 0;
    if (!SendFramebufferUpdateRequest(client, 0, 0, client->width, client->height, FALSE)) return 0;
    for (int attempt = 0; attempt < 15 && !updated; attempt++) {
        int ready = WaitForMessage(client, 500000);
        if (ready < 0 || (ready > 0 && !HandleRFBServerMessage(client))) return 0;
    }
    if (!updated || !client->frameBuffer) return 0;
    size_t pixels = (size_t)client->width * client->height;
    unsigned char *rgb = malloc(pixels * 3);
    if (!rgb) return 0;
    for (size_t index = 0; index < pixels; index++) {
        const uint8_t *value = client->frameBuffer + index * 4;
        uint32_t pixel = client->format.bigEndian
            ? ((uint32_t)value[0] << 24) | ((uint32_t)value[1] << 16) | ((uint32_t)value[2] << 8) | value[3]
            : ((uint32_t)value[3] << 24) | ((uint32_t)value[2] << 16) | ((uint32_t)value[1] << 8) | value[0];
        rgb[index * 3] = (pixel >> client->format.redShift) & 255;
        rgb[index * 3 + 1] = (pixel >> client->format.greenShift) & 255;
        rgb[index * 3 + 2] = (pixel >> client->format.blueShift) & 255;
    }
    png_image image = {0};
    image.version = PNG_IMAGE_VERSION;
    image.width = client->width;
    image.height = client->height;
    image.format = PNG_FORMAT_RGB;
    int success = png_image_write_to_file(&image, path, 0, rgb, 0, NULL);
    free(rgb);
    return success;
}

int main(int argc, char **argv) {
    const char *actions = getenv("GITHUB_ACTIONS");
    const char *disposable = getenv("RD_QA_DISPOSABLE");
    if (!actions || strcmp(actions, "true") || !disposable || strcmp(disposable, "github-hosted")
        || argc != 3 || !fgets(fixture_password, sizeof(fixture_password), stdin)) return 2;
    fixture_password[strcspn(fixture_password, "\r\n")] = 0;
    if (strlen(fixture_password) < 16 || strspn(fixture_password, "abcdefghijklmnopqrstuvwxyz23456789")
        != strlen(fixture_password)) return 2;
    rfbClientLog = quiet;
    rfbClientErr = quiet;
    rfbClient *client = rfbGetClient(8, 3, 4);
    if (!client) return 2;
    uint32_t schemes[] = {rfbARD};
    SetClientAuthSchemes(client, schemes, 1);
    client->GetCredential = test_user;
    client->appData.shareDesktop = TRUE;
    client->appData.viewOnly = TRUE;
    client->appData.encodingsString = "raw";
    client->MallocFrameBuffer = allocate_frame;
    client->FinishedFrameBufferUpdate = finished_frame;
    client->connectTimeout = 4;
    client->readTimeout = 5;
    int local_argc = 2;
    char program[] = "rd-guest-ard";
    char peer[] = "127.0.0.1::5900";
    char *local_argv[] = {program, peer, NULL};
    if (!rfbInitClient(client, &local_argc, local_argv)) return 3;
    explicit_bzero(fixture_password, sizeof(fixture_password));
    if (client->authScheme != rfbARD) return 3;
    if (!write_frame(client, argv[1])) return 4;
    puts("authenticated-frame");
    fflush(stdout);
    char command[24];
    if (fgets(command, sizeof(command), stdin) && !strcmp(command, "capture\n")) {
        if (!write_frame(client, argv[2])) return 5;
        puts("second-frame");
    }
    free(client->frameBuffer);
    client->frameBuffer = NULL;
    rfbClientCleanup(client);
    return 0;
}
