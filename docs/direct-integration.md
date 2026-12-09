# Direct integration internals

The optional Direct backend reduces picker-to-CSP latency by calling a profiled
internal RGB setter. It is intentionally narrow, version-gated, and backed by
the Legacy CV compatibility path.

## Supported profile

| CSP version | Architecture | PE timestamp | SizeOfImage | Setter RVA |
| --- | --- | --- | --- | --- |
| 4.0.10 | x64 | `0x69845109` | `0x0564B000` | `0x00E94AF0` |

The address is always calculated as the running executable's module base plus
the profile RVA. No absolute virtual address is stored or called.

## Validation sequence

Before attaching, the Python host checks:

1. The target window belongs to `CLIPStudioPaint.exe`.
2. The process and executable are x64.
3. The PE timestamp and `SizeOfImage` match a known profile.
4. Masked bytes at the setter RVA match the reviewed signature.

The injected bridge repeats the loaded-image checks before validation and before
every color call. An unsupported or updated CSP build is rejected safely.

## UI-thread execution

The host installs a thread-specific `WH_CALLWNDPROC` hook for CSP's main window.
Windows loads the bridge into that process for the hook. A private registered
message, sent through a bounded `SendMessageTimeout`, asks the hook to validate
or apply the latest color while CSP's own UI thread dispatches the message.

The bridge does not create a remote worker thread. This matters because CSP's
color setter updates UI-owned state and notification machinery.

## IPC boundary

The shared block is scoped to the host and target process IDs plus a per-attach
nonce. It carries:

- one strict profile blob;
- one 12-byte packed RGB value;
- validation and request sequence numbers;
- acknowledgement and diagnostic status.

Each 8-bit channel is replicated across its 32-bit component. For example,
`#12ABEF` is serialized as:

```text
12 12 12 12 AB AB AB AB EF EF EF EF
```

The bridge exports only attach, set-color, and detach operations. It provides no
arbitrary address, function, memory-read, or memory-write interface.

## Lifecycle and responsiveness

- The Python backend owns the bridge on a worker thread, never the Tk UI thread.
- A latest-value slot coalesces rapid input at the intended update rate.
- IPC calls have bounded timeouts so CSP cannot indefinitely stall the picker.
- CSP process changes cause a clean detach and profile revalidation.
- Auto mode routes a failed Direct update through Legacy CV using the exact RGB
  request when possible.

## Limitations

- Direct currently covers picker-to-CSP RGB writes only.
- CSP-to-picker read-back still samples the foreground swatch; keep CSP's docked
  Color Wheel visible.
- CSP and the picker must run at compatible Windows integrity levels.
- Endpoint-security products may warn about hook-loaded DLLs.
- Every CSP update must be independently reviewed before adding a profile.

Native source and build details are in [../native/README.md](../native/README.md).
