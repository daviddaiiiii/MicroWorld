# Legacy server handoff format

This template records the fields supported by the legacy handoff parser. Store a private copy in pathology_harness/server.local.md when using this format. Use
the [server registration instructions](../pathology_harness/harness.py) for
viewer setup and benchmark preflight. Store credentials and private keys in
the operating system's SSH or keychain facilities.

## Server workspace

- **Remote workspace:** `<absolute remote workspace path>`
- **Remote home/storage check path:** `<absolute remote home or storage path>`
- **Documented Python executable:** `<absolute path to python>`

## Allocations and recovery details

- **Permitted GPU IDs:** `<for example: 2 and 3>`
- **Primary package mirror:** `<approved mirror URL>`
- **Model mirror:** `<approved mirror URL>`
- **Any current access or queue constraints:**
