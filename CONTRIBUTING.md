# Contributing to Paroclaw

Thanks for considering a contribution.

## Before opening a pull request

- Explain the hardware/board tested, ESP32 Arduino core version, and exact reproduction steps.
- Keep hardware actions bounded and allowlisted. Do not expose arbitrary code execution or unrestricted GPIO access through model-generated arguments.
- Never auto-format LittleFS or erase stored data during ordinary startup or upgrades.
- Do not commit Wi-Fi credentials, Ollama secrets, private LAN details, logs containing personal data, or generated build artifacts.
- Include a short test report and update the documentation/changelog when behavior changes.

## License and attribution

By submitting a contribution, you agree that it is provided under the project's GNU GPL-3.0-only license. Keep existing copyright and SPDX notices intact. Add your own copyright notice only for files or substantial portions where you hold copyright.

Forks and redistributed modified versions must comply with the GPL. Please keep the upstream project link and identify significant modifications in your fork's README or release notes; this attribution request does not add extra legal conditions beyond the GPL.
