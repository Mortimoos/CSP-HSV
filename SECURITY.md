# Security policy

## Supported version

Security fixes are applied to the latest maintained release on the `main` branch.
Older builds should be upgraded before reporting a problem.

## Reporting a vulnerability

Please do not disclose a suspected vulnerability in a public issue. Use GitHub's
private vulnerability reporting for this repository when available, or contact
the maintainer privately through the
[Mortimoos GitHub profile](https://github.com/Mortimoos).

Include the affected release, Windows version, Clip Studio Paint version,
integration mode, reproduction steps, and expected impact. Do not attach CSP
binaries, credentials, personal documents, or unrelated process dumps.

## Direct integration boundary

The optional native bridge is deliberately limited to attaching to a detected
CSP window, setting one packed RGB color, and detaching. It validates the exact
CSP build before every internal call and marshals execution onto CSP's UI thread.
It does not expose a general-purpose remote-memory API or modify CSP files.

If validation fails, Auto mode falls back to Legacy CV. Users who do not permit
Windows hook-based interoperability can select Legacy CV permanently.
