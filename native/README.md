# CSP direct-color bridge

`csp_direct_bridge.cpp` is an optional x64 interoperability bridge. It exposes
only three host operations: attach to the detected CSP window, set one packed
RGB color, and detach.

The bridge uses a thread-specific `WH_CALLWNDPROC` hook. Windows loads the DLL
into CSP for that hook, and a bounded `SendMessageTimeout` causes the color
setter to run only while CSP's own UI thread dispatches the bridge's private
registered message. It does not create a remote thread, write arbitrary remote
memory, or modify CSP files.

Build with an x64 Visual Studio C++ toolchain:

```powershell
.\native\build_native.ps1
```

The output is `native\bin\csp_direct_bridge.dll`. The top-level application
build script packages this DLL next to the Python modules inside the one-file
bundle.
