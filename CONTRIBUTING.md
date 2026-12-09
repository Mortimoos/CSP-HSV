# Contributing

Bug reports, documentation improvements and focused pull requests are welcome.
Contributions are provided under the CSP Color Picker Source-Available License (see LICENSE). Submit only material
you have the right to share. Never include CSP binaries, artwork, credentials,
local settings or process dumps.

## Development

Use Windows and Python 3.13 x64. Install `requirements-build.txt` in a virtual
environment. Run `python -m unittest discover -s tests -v`. Build the native bridge
with `native/build_native.ps1 -WithTestTarget`, then run
`python tests/native_bridge_smoke.py`. The smoke target is synthetic; it does not
prove compatibility with a real CSP installation.

## Layout

| Path | Responsibility |
| --- | --- |
| OKLCH-HSV.py | Existing Tk UI, color conversions, CV backend, settings and tray |
| csp_direct.py | Validated native transport and coalescing worker |
| csp_direct_profiles.py | Exact supported CSP build identities |
| native/ | Bridge and synthetic UI-thread test target |
| scripts/ | Validation, license collection and release packaging |
| tests/ | Automated regression tests |
| docs/ | Architecture, screenshots and release validation |

Keep focused changes and preserve the existing palette appearance and controls.
Avoid broad rewrites of working UI code. Explain the problem, changed behavior
and actual verification in each pull request. Separate automated checks from
real CSP, mouse and tablet testing. Use `build_csp_color_picker.ps1` for packaging.

## Integration changes

Never weaken Direct validation to support a new version. Independently validate
its architecture, timestamp, image size and signature. Execute color changes on
CSP's own UI thread. Do not add general remote-memory operations or ship CSP
files. See [Direct integration](docs/direct-integration.md).

Before a stable release test both models, numeric editing, read-back, Direct and
Legacy CV, resize/move, focus, hotkeys/tray, reopen, multiple monitors and a clean
Windows environment. Record failures and untested hardware explicitly.
