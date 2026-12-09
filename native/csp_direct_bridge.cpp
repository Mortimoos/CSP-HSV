#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <cstdint>
#include <cstring>
#include <cwchar>

namespace {

constexpr std::uint32_t kProfileMagic = 0x31504643;  // "CFP1"
constexpr std::uint16_t kProtocolVersion = 1;
constexpr std::uint16_t kAmd64Machine = IMAGE_FILE_MACHINE_AMD64;
constexpr std::uint32_t kSharedMagic = 0x31445343;   // "CSD1"
constexpr std::uint32_t kValidateCommand = 1;
constexpr std::uint32_t kSetColorCommand = 2;
constexpr wchar_t kMessageName[] = L"CSPHSV.DirectColor.UIThread.v1";

enum Status : LONG {
    kStatusIdle = 0,
    kStatusOk = 1,
    kStatusBadMapping = -1,
    kStatusWrongProcess = -2,
    kStatusWrongThread = -3,
    kStatusBadPe = -4,
    kStatusWrongMachine = -5,
    kStatusWrongTimestamp = -6,
    kStatusWrongImageSize = -7,
    kStatusBadRva = -8,
    kStatusBadSignature = -9,
    kStatusNotExecutable = -10,
    kStatusCallException = -11,
    kStatusBadColorPayload = -12,
};

#pragma pack(push, 1)
struct ProfileBlob {
    std::uint32_t magic;
    std::uint16_t protocol_version;
    std::uint16_t machine;
    std::uint32_t pe_timestamp;
    std::uint32_t image_size;
    std::uint32_t setter_rva;
    std::uint8_t signature_length;
    std::uint8_t reserved[3];
    std::uint8_t signature[32];
    std::uint8_t signature_mask[32];
};
#pragma pack(pop)

static_assert(sizeof(ProfileBlob) == 88, "ProfileBlob layout changed");

struct PWRGBColor {
    std::uint32_t r;
    std::uint32_t g;
    std::uint32_t b;
};

static_assert(sizeof(PWRGBColor) == 12, "PWRGBColor must be exactly 12 bytes");

struct SharedBlock {
    std::uint32_t magic;
    std::uint16_t protocol_version;
    std::uint16_t reserved;
    std::uint32_t host_pid;
    std::uint32_t target_pid;
    std::uint32_t target_thread_id;
    std::uint32_t attach_nonce;
    ProfileBlob profile;
    volatile LONG validation_sequence;
    volatile LONG validation_ack;
    volatile LONG request_sequence;
    volatile LONG request_ack;
    volatile LONG status;
    PWRGBColor color;
};

HMODULE g_module = nullptr;
UINT g_message = 0;

// Host-process state.  The injected mapping of this DLL gets an independent
// copy of these globals; communication happens only through SharedBlock.
HHOOK g_host_hook = nullptr;
HANDLE g_host_mapping = nullptr;
SharedBlock* g_host_shared = nullptr;
HWND g_host_target_hwnd = nullptr;
DWORD g_host_target_pid = 0;
DWORD g_host_attach_nonce = 0;

// Target-process state, initialized lazily by the private UI-thread message.
HANDLE g_target_mapping = nullptr;
SharedBlock* g_target_shared = nullptr;
DWORD g_target_host_pid = 0;
DWORD g_target_attach_nonce = 0;

UINT EnsureMessage() {
    if (g_message == 0) {
        g_message = RegisterWindowMessageW(kMessageName);
    }
    return g_message;
}

void CopyDiagnostic(wchar_t* output, DWORD capacity, const wchar_t* text) {
    if (output == nullptr || capacity == 0) {
        return;
    }
    wcsncpy_s(output, capacity, text != nullptr ? text : L"", _TRUNCATE);
}

const wchar_t* StatusText(LONG status) {
    switch (status) {
        case kStatusOk: return L"Direct integration linked";
        case kStatusBadMapping: return L"Direct IPC block is invalid";
        case kStatusWrongProcess: return L"Direct IPC targeted the wrong process";
        case kStatusWrongThread: return L"Refused to call CSP outside its UI thread";
        case kStatusBadPe: return L"Running CSP has an invalid in-memory PE header";
        case kStatusWrongMachine: return L"Running CSP is not the profiled x64 build";
        case kStatusWrongTimestamp: return L"CSP PE timestamp does not match the profile";
        case kStatusWrongImageSize: return L"CSP image size does not match the profile";
        case kStatusBadRva: return L"CSP setter RVA is outside the loaded image";
        case kStatusBadSignature: return L"CSP setter signature does not match the profile";
        case kStatusNotExecutable: return L"CSP setter address is not executable memory";
        case kStatusCallException: return L"CSP rejected the direct color call";
        case kStatusBadColorPayload: return L"Direct color payload is malformed";
        default: return L"Direct integration did not acknowledge the request";
    }
}

void MappingName(
    wchar_t* output,
    std::size_t capacity,
    DWORD target_pid,
    DWORD host_pid,
    DWORD nonce
) {
    swprintf_s(
        output,
        capacity,
        L"Local\\CSPHSV.Direct.%lu.%lu.%08lX",
        static_cast<unsigned long>(target_pid),
        static_cast<unsigned long>(host_pid),
        static_cast<unsigned long>(nonce)
    );
}

void CloseTargetMapping() {
    if (g_target_shared != nullptr) {
        UnmapViewOfFile(g_target_shared);
        g_target_shared = nullptr;
    }
    if (g_target_mapping != nullptr) {
        CloseHandle(g_target_mapping);
        g_target_mapping = nullptr;
    }
    g_target_host_pid = 0;
    g_target_attach_nonce = 0;
}

SharedBlock* OpenTargetMapping(DWORD host_pid, DWORD nonce) {
    const DWORD target_pid = GetCurrentProcessId();
    if (g_target_shared != nullptr
        && g_target_host_pid == host_pid
        && g_target_attach_nonce == nonce) {
        return g_target_shared;
    }
    CloseTargetMapping();

    wchar_t name[96] = {};
    MappingName(
        name,
        sizeof(name) / sizeof(name[0]),
        target_pid,
        host_pid,
        nonce
    );
    g_target_mapping = OpenFileMappingW(FILE_MAP_READ | FILE_MAP_WRITE, FALSE, name);
    if (g_target_mapping == nullptr) {
        return nullptr;
    }
    g_target_shared = static_cast<SharedBlock*>(MapViewOfFile(
        g_target_mapping,
        FILE_MAP_READ | FILE_MAP_WRITE,
        0,
        0,
        sizeof(SharedBlock)
    ));
    if (g_target_shared == nullptr) {
        CloseTargetMapping();
        return nullptr;
    }
    g_target_host_pid = host_pid;
    g_target_attach_nonce = nonce;
    return g_target_shared;
}

LONG ValidateTarget(SharedBlock* shared, std::uint8_t** setter_out) {
    if (shared == nullptr
        || shared->magic != kSharedMagic
        || shared->protocol_version != kProtocolVersion
        || shared->host_pid != g_target_host_pid
        || shared->attach_nonce != g_target_attach_nonce
        || shared->profile.magic != kProfileMagic
        || shared->profile.protocol_version != kProtocolVersion) {
        return kStatusBadMapping;
    }
    if (shared->target_pid != GetCurrentProcessId()) {
        return kStatusWrongProcess;
    }
    if (shared->target_thread_id != GetCurrentThreadId()) {
        return kStatusWrongThread;
    }

    auto* base = reinterpret_cast<std::uint8_t*>(GetModuleHandleW(nullptr));
    if (base == nullptr) {
        return kStatusBadPe;
    }

    __try {
        const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
        if (dos->e_magic != IMAGE_DOS_SIGNATURE || dos->e_lfanew <= 0) {
            return kStatusBadPe;
        }
        const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
        if (nt->Signature != IMAGE_NT_SIGNATURE
            || nt->OptionalHeader.Magic != IMAGE_NT_OPTIONAL_HDR64_MAGIC) {
            return kStatusBadPe;
        }
        const auto& profile = shared->profile;
        if (nt->FileHeader.Machine != profile.machine || profile.machine != kAmd64Machine) {
            return kStatusWrongMachine;
        }
        if (nt->FileHeader.TimeDateStamp != profile.pe_timestamp) {
            return kStatusWrongTimestamp;
        }
        if (nt->OptionalHeader.SizeOfImage != profile.image_size) {
            return kStatusWrongImageSize;
        }
        if (profile.signature_length == 0
            || profile.signature_length > sizeof(profile.signature)
            || profile.setter_rva >= profile.image_size
            || profile.setter_rva + profile.signature_length > profile.image_size) {
            return kStatusBadRva;
        }

        auto* setter = base + profile.setter_rva;
        MEMORY_BASIC_INFORMATION memory = {};
        if (VirtualQuery(setter, &memory, sizeof(memory)) != sizeof(memory)) {
            return kStatusNotExecutable;
        }
        const DWORD protection = memory.Protect & 0xFF;
        const bool executable = protection == PAGE_EXECUTE
            || protection == PAGE_EXECUTE_READ
            || protection == PAGE_EXECUTE_READWRITE
            || protection == PAGE_EXECUTE_WRITECOPY;
        if (!executable || (memory.Protect & (PAGE_GUARD | PAGE_NOACCESS)) != 0) {
            return kStatusNotExecutable;
        }

        for (std::uint8_t index = 0; index < profile.signature_length; ++index) {
            const auto mask = profile.signature_mask[index];
            if ((setter[index] & mask) != (profile.signature[index] & mask)) {
                return kStatusBadSignature;
            }
        }
        *setter_out = setter;
        return kStatusOk;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return kStatusBadPe;
    }
}

void HandleValidation(SharedBlock* shared) {
    std::uint8_t* setter = nullptr;
    const LONG status = ValidateTarget(shared, &setter);
    InterlockedExchange(&shared->status, status);
    MemoryBarrier();
    InterlockedExchange(&shared->validation_ack, shared->validation_sequence);
}

void HandleSetColor(SharedBlock* shared) {
    const LONG sequence = shared->request_sequence;
    if (sequence == shared->request_ack) {
        return;
    }

    std::uint8_t* setter_address = nullptr;
    LONG status = ValidateTarget(shared, &setter_address);
    if (status == kStatusOk) {
        const PWRGBColor color = shared->color;
        using SetCurrentRGBColor = void(__fastcall*)(const PWRGBColor*, int);
        const auto setter = reinterpret_cast<SetCurrentRGBColor>(setter_address);
        __try {
            setter(&color, 0);
        } __except (EXCEPTION_EXECUTE_HANDLER) {
            status = kStatusCallException;
        }
    }

    InterlockedExchange(&shared->status, status);
    MemoryBarrier();
    InterlockedExchange(&shared->request_ack, sequence);
}

bool SendToUiThread(HWND target, WPARAM w_param, LPARAM l_param, DWORD timeout_ms) {
    DWORD_PTR ignored_result = 0;
    return SendMessageTimeoutW(
        target,
        g_message,
        w_param,
        l_param,
        SMTO_ABORTIFHUNG | SMTO_BLOCK,
        timeout_ms,
        &ignored_result
    ) != 0;
}

void DetachHost() {
    if (g_host_hook != nullptr) {
        UnhookWindowsHookEx(g_host_hook);
        g_host_hook = nullptr;
    }
    if (g_host_shared != nullptr) {
        UnmapViewOfFile(g_host_shared);
        g_host_shared = nullptr;
    }
    if (g_host_mapping != nullptr) {
        CloseHandle(g_host_mapping);
        g_host_mapping = nullptr;
    }
    g_host_target_hwnd = nullptr;
    g_host_target_pid = 0;
    g_host_attach_nonce = 0;
}

bool IsRepeatedByte(std::uint32_t value) {
    const std::uint8_t byte = static_cast<std::uint8_t>(value & 0xFF);
    return value == static_cast<std::uint32_t>(byte) * 0x01010101u;
}

}  // namespace

extern "C" __declspec(dllexport) LRESULT CALLBACK CspDirect_HookProc(
    int code,
    WPARAM w_param,
    LPARAM l_param
) {
    if (code >= 0 && l_param != 0) {
        const auto* message = reinterpret_cast<const CWPSTRUCT*>(l_param);
        const UINT private_message = EnsureMessage();
        if (private_message != 0 && message->message == private_message) {
            const DWORD host_pid = static_cast<DWORD>(message->wParam);
            const auto encoded = static_cast<std::uint64_t>(message->lParam);
            const DWORD command = static_cast<DWORD>(encoded & 0xFFFFFFFFu);
            const DWORD nonce = static_cast<DWORD>(encoded >> 32);
            SharedBlock* shared = OpenTargetMapping(host_pid, nonce);
            if (shared != nullptr) {
                if (command == kValidateCommand) {
                    HandleValidation(shared);
                } else if (command == kSetColorCommand) {
                    HandleSetColor(shared);
                }
            }
        }
    }
    return CallNextHookEx(nullptr, code, w_param, l_param);
}

extern "C" __declspec(dllexport) int __stdcall CspDirect_Attach(
    HWND target,
    const void* profile_data,
    DWORD profile_size,
    DWORD timeout_ms,
    wchar_t* diagnostic,
    DWORD diagnostic_capacity
) {
    DetachHost();
    if (EnsureMessage() == 0) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"Could not register the direct bridge message");
        return FALSE;
    }
    if (!IsWindow(target) || profile_data == nullptr || profile_size != sizeof(ProfileBlob)) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"Invalid direct bridge attach request");
        return FALSE;
    }
    const auto* profile = static_cast<const ProfileBlob*>(profile_data);
    if (profile->magic != kProfileMagic
        || profile->protocol_version != kProtocolVersion
        || profile->machine != kAmd64Machine
        || profile->signature_length == 0
        || profile->signature_length > sizeof(profile->signature)) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"Invalid or unsupported CSP profile blob");
        return FALSE;
    }

    DWORD target_pid = 0;
    const DWORD target_thread = GetWindowThreadProcessId(target, &target_pid);
    if (target_thread == 0 || target_pid == 0 || target_pid == GetCurrentProcessId()) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"Target is not a separate CSP window process");
        return FALSE;
    }

    wchar_t mapping_name[96] = {};
    const DWORD host_pid = GetCurrentProcessId();
    LARGE_INTEGER counter = {};
    QueryPerformanceCounter(&counter);
    g_host_attach_nonce = static_cast<DWORD>(
        counter.QuadPart ^ (static_cast<ULONGLONG>(target_pid) << 17) ^ host_pid
    );
    if (g_host_attach_nonce == 0) {
        g_host_attach_nonce = 1;
    }
    MappingName(
        mapping_name,
        sizeof(mapping_name) / sizeof(mapping_name[0]),
        target_pid,
        host_pid,
        g_host_attach_nonce
    );
    g_host_mapping = CreateFileMappingW(
        INVALID_HANDLE_VALUE,
        nullptr,
        PAGE_READWRITE,
        0,
        sizeof(SharedBlock),
        mapping_name
    );
    if (g_host_mapping == nullptr) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"Could not create the direct IPC block");
        DetachHost();
        return FALSE;
    }
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"A direct bridge is already attached to this CSP process");
        DetachHost();
        return FALSE;
    }

    g_host_shared = static_cast<SharedBlock*>(MapViewOfFile(
        g_host_mapping,
        FILE_MAP_READ | FILE_MAP_WRITE,
        0,
        0,
        sizeof(SharedBlock)
    ));
    if (g_host_shared == nullptr) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"Could not map the direct IPC block");
        DetachHost();
        return FALSE;
    }
    std::memset(g_host_shared, 0, sizeof(SharedBlock));
    g_host_shared->magic = kSharedMagic;
    g_host_shared->protocol_version = kProtocolVersion;
    g_host_shared->host_pid = host_pid;
    g_host_shared->target_pid = target_pid;
    g_host_shared->target_thread_id = target_thread;
    g_host_shared->attach_nonce = g_host_attach_nonce;
    std::memcpy(&g_host_shared->profile, profile, sizeof(ProfileBlob));
    g_host_target_hwnd = target;
    g_host_target_pid = target_pid;

    g_host_hook = SetWindowsHookExW(
        WH_CALLWNDPROC,
        CspDirect_HookProc,
        g_module,
        target_thread
    );
    if (g_host_hook == nullptr) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"Could not install the CSP UI-thread hook");
        DetachHost();
        return FALSE;
    }

    const LONG sequence = InterlockedIncrement(&g_host_shared->validation_sequence);
    const LPARAM validate_message = static_cast<LPARAM>(
        (static_cast<std::uint64_t>(g_host_attach_nonce) << 32)
        | kValidateCommand
    );
    if (!SendToUiThread(
            target,
            host_pid,
            validate_message,
            timeout_ms == 0 ? 250 : timeout_ms
        )
        || InterlockedCompareExchange(
            &g_host_shared->validation_ack,
            0,
            0
        ) != sequence) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"CSP UI thread did not acknowledge direct integration");
        DetachHost();
        return FALSE;
    }
    const LONG status = g_host_shared->status;
    if (status != kStatusOk) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, StatusText(status));
        DetachHost();
        return FALSE;
    }

    CopyDiagnostic(diagnostic, diagnostic_capacity, StatusText(kStatusOk));
    return TRUE;
}

extern "C" __declspec(dllexport) int __stdcall CspDirect_SetColor(
    const void* packed_color,
    DWORD packed_size,
    DWORD timeout_ms,
    wchar_t* diagnostic,
    DWORD diagnostic_capacity
) {
    if (g_host_hook == nullptr
        || g_host_shared == nullptr
        || g_host_target_hwnd == nullptr
        || !IsWindow(g_host_target_hwnd)) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"Direct bridge is not attached");
        return FALSE;
    }
    if (packed_color == nullptr || packed_size != sizeof(PWRGBColor)) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, StatusText(kStatusBadColorPayload));
        return FALSE;
    }
    PWRGBColor color = {};
    std::memcpy(&color, packed_color, sizeof(color));
    if (!IsRepeatedByte(color.r) || !IsRepeatedByte(color.g) || !IsRepeatedByte(color.b)) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, StatusText(kStatusBadColorPayload));
        return FALSE;
    }

    g_host_shared->color = color;
    MemoryBarrier();
    const LONG sequence = InterlockedIncrement(&g_host_shared->request_sequence);
    const LPARAM color_message = static_cast<LPARAM>(
        (static_cast<std::uint64_t>(g_host_attach_nonce) << 32)
        | kSetColorCommand
    );
    if (!SendToUiThread(
            g_host_target_hwnd,
            GetCurrentProcessId(),
            color_message,
            timeout_ms == 0 ? 60 : timeout_ms
        )
        || InterlockedCompareExchange(
            &g_host_shared->request_ack,
            0,
            0
        ) != sequence) {
        CopyDiagnostic(diagnostic, diagnostic_capacity, L"CSP UI thread timed out applying the direct color");
        return FALSE;
    }
    const LONG status = g_host_shared->status;
    CopyDiagnostic(diagnostic, diagnostic_capacity, StatusText(status));
    return status == kStatusOk ? TRUE : FALSE;
}

extern "C" __declspec(dllexport) void __stdcall CspDirect_Detach() {
    DetachHost();
}

BOOL WINAPI DllMain(HINSTANCE instance, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_module = instance;
        DisableThreadLibraryCalls(instance);
    } else if (reason == DLL_PROCESS_DETACH) {
        CloseTargetMapping();
    }
    return TRUE;
}
