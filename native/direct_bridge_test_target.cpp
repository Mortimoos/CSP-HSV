#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <cstdint>
#include <cstdio>

namespace {

struct PWRGBColor {
    std::uint32_t r;
    std::uint32_t g;
    std::uint32_t b;
};

HWND g_window = nullptr;
DWORD g_ui_thread = 0;

LRESULT CALLBACK WindowProcedure(HWND window, UINT message, WPARAM w_param, LPARAM l_param) {
    if (message == WM_CLOSE) {
        DestroyWindow(window);
        return 0;
    }
    if (message == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(window, message, w_param, l_param);
}

}  // namespace

extern "C" __declspec(dllexport) __declspec(noinline) void __fastcall
TestSetCurrentRGBColor(const PWRGBColor* color, int transparent) {
    if (color == nullptr || transparent != 0 || g_window == nullptr) {
        return;
    }
    const bool on_ui_thread = GetCurrentThreadId() == g_ui_thread;
    wchar_t title[96] = {};
    swprintf_s(
        title,
        L"CSPHSV_TEST:%02X%02X%02X:%s",
        static_cast<unsigned int>(color->r & 0xFF),
        static_cast<unsigned int>(color->g & 0xFF),
        static_cast<unsigned int>(color->b & 0xFF),
        on_ui_thread ? L"UI" : L"WRONG_THREAD"
    );
    SetWindowTextW(g_window, title);
}

int wmain() {
    g_ui_thread = GetCurrentThreadId();
    const HINSTANCE instance = GetModuleHandleW(nullptr);
    const wchar_t class_name[] = L"CSPHSVDirectBridgeTestWindow";

    WNDCLASSW window_class = {};
    window_class.hInstance = instance;
    window_class.lpfnWndProc = WindowProcedure;
    window_class.lpszClassName = class_name;
    if (!RegisterClassW(&window_class) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) {
        return 2;
    }

    g_window = CreateWindowExW(
        0,
        class_name,
        L"CSPHSV_TEST:READY",
        WS_OVERLAPPED,
        0,
        0,
        100,
        100,
        nullptr,
        nullptr,
        instance,
        nullptr
    );
    if (g_window == nullptr) {
        return 3;
    }

    const auto base = reinterpret_cast<std::uintptr_t>(instance);
    const auto setter = reinterpret_cast<std::uintptr_t>(&TestSetCurrentRGBColor);
    std::printf(
        "%llu %llu %llu\n",
        static_cast<unsigned long long>(reinterpret_cast<std::uintptr_t>(g_window)),
        static_cast<unsigned long long>(base),
        static_cast<unsigned long long>(setter)
    );
    std::fflush(stdout);

    MSG message = {};
    while (GetMessageW(&message, nullptr, 0, 0) > 0) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
    return 0;
}
