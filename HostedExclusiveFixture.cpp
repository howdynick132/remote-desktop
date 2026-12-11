#include <windows.h>
#include <d3d11.h>
#include <wrl/client.h>
#include <cstdio>

using Microsoft::WRL::ComPtr;

static LRESULT CALLBACK WindowProc(HWND window, UINT message, WPARAM w, LPARAM l) {
    if (message == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(window, message, w, l);
}

int wmain() {
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    const UINT width = GetSystemMetrics(SM_CXSCREEN);
    const UINT height = GetSystemMetrics(SM_CYSCREEN);
    const HINSTANCE instance = GetModuleHandleW(nullptr);
    WNDCLASSW cls {};
    cls.lpfnWndProc = WindowProc;
    cls.hInstance = instance;
    cls.hCursor = LoadCursorW(nullptr, IDC_CROSS);
    cls.lpszClassName = L"RemoteDesktopHostedExclusive";
    if (!RegisterClassW(&cls)) return 1;
    const HWND window = CreateWindowW(cls.lpszClassName, L"Synthetic DXGI fullscreen fixture",
        WS_POPUP, 0, 0, static_cast<int>(width), static_cast<int>(height), nullptr, nullptr, instance, nullptr);
    if (!window) return 1;
    ShowWindow(window, SW_SHOW);
    SetForegroundWindow(window);
    SetFocus(window);

    DXGI_SWAP_CHAIN_DESC desc {};
    desc.BufferDesc.Width = width;
    desc.BufferDesc.Height = height;
    desc.BufferDesc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    desc.SampleDesc.Count = 1;
    desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    desc.BufferCount = 2;
    desc.OutputWindow = window;
    desc.Windowed = TRUE;
    desc.SwapEffect = DXGI_SWAP_EFFECT_DISCARD;
    desc.Flags = DXGI_SWAP_CHAIN_FLAG_ALLOW_MODE_SWITCH;

    ComPtr<IDXGISwapChain> swap;
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    HRESULT result = D3D11CreateDeviceAndSwapChain(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
        0, nullptr, 0, D3D11_SDK_VERSION, &desc, &swap, &device, nullptr, &context);
    if (FAILED(result)) {
        std::printf("{\"available\":false,\"phase\":\"hardware-device\",\"reason\":%ld}\n", result);
        return 0;
    }
    result = swap->SetFullscreenState(TRUE, nullptr);
    BOOL fullscreen = FALSE;
    const HRESULT queried = swap->GetFullscreenState(&fullscreen, nullptr);
    if (FAILED(result) || FAILED(queried) || !fullscreen) {
        std::printf("{\"available\":false,\"phase\":\"fullscreen-state\",\"reason\":%ld,\"queried\":%ld}\n",
            result, queried);
        return 0;
    }

    ComPtr<ID3D11Texture2D> buffer;
    ComPtr<ID3D11RenderTargetView> view;
    if (FAILED(swap->GetBuffer(0, IID_PPV_ARGS(&buffer))) ||
        FAILED(device->CreateRenderTargetView(buffer.Get(), nullptr, &view))) {
        swap->SetFullscreenState(FALSE, nullptr);
        return 1;
    }
    SetCursorPos(304, 200);
    INPUT mouse {};
    mouse.type = INPUT_MOUSE;
    mouse.mi.dx = 1;
    mouse.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_MOVE_NOCOALESCE;
    SendInput(1, &mouse, sizeof(mouse));
    SetCursorPos(305, 200);
    SetCursor(cls.hCursor);
    CURSORINFO cursor {};
    cursor.cbSize = sizeof(cursor);
    int visibilityCalls = 0;
    for (int attempt=0; attempt<8; attempt++) {
        if (GetCursorInfo(&cursor) && (cursor.flags & CURSOR_SHOWING)) break;
        ShowCursor(TRUE);
        visibilityCalls++;
        Sleep(20);
    }
    GetCursorInfo(&cursor);
    const float color[] = {0.29f, 0.70f, 0.20f, 1.f};
    context->ClearRenderTargetView(view.Get(), color);
    swap->Present(1, 0);
    std::printf("{\"available\":true,\"fullscreen\":true,\"x\":%ld,\"y\":%ld,\"screenWidth\":%u,\"screenHeight\":%u,\"flags\":%lu}\n",
        cursor.ptScreenPos.x, cursor.ptScreenPos.y, width, height, cursor.flags);
    std::fflush(stdout);
    const auto timeLimit = GetTickCount64() + 6500;
    while (GetTickCount64() < timeLimit) {
        MSG message;
        while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
        context->ClearRenderTargetView(view.Get(), color);
        if (FAILED(swap->Present(1, 0))) break;
        Sleep(10);
    }
    for (int i=0; i<visibilityCalls; i++) ShowCursor(FALSE);
    swap->SetFullscreenState(FALSE, nullptr);
    DestroyWindow(window);
    return 0;
}
