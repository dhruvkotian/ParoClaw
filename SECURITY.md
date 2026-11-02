# Security policy

Paroclaw can cause physical hardware changes through model-generated tool calls. Treat it as experimental firmware and do not connect safety-critical equipment.

## Reporting

Please report vulnerabilities privately to the maintainer through the GitHub repository's Security Advisories feature, rather than posting exploitable details in a public issue.

## Current limitations

- Wi-Fi and Ollama traffic use the configured HTTP endpoint. This release does not provide TLS certificate validation or authenticated Ollama access.
- The GPIO allowlist is not a substitute for checking the exact development-board schematic.
- Tool execution is bounded by firmware allowlists and call limits, but a model can still misunderstand user intent.
- Persistent logs may contain prompts and model replies. Do not enter secrets or sensitive personal information into the serial chat.
- Tool results reflect firmware execution/readback, not independent validation of attached circuits.
