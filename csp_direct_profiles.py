"""Version-specific profiles for the optional CSP direct-color bridge.

Every profile is deliberately strict.  A CSP update must match the PE machine,
timestamp, SizeOfImage, and masked bytes at the setter RVA before the bridge is
allowed to call any internal code.  Add a new profile only after independently
verifying the target build.
"""

DIRECT_CSP_PROFILES = (
    {
        "id": "clip-studio-paint-4.0.10-win64",
        "product_version": "4.0.10",
        "machine": 0x8664,  # IMAGE_FILE_MACHINE_AMD64
        "pe_timestamp": 0x69845109,
        "image_size": 0x0564B000,
        "setter_rva": 0x00E94AF0,
        "signature": bytes.fromhex(
            "48 89 5C 24 08 57 48 81 EC 80 00 00 00 48 8B F9"
        ),
        "signature_mask": bytes.fromhex(
            "FF FF FF FF FF FF FF FF FF FF FF FF FF FF FF FF"
        ),
    },
)
