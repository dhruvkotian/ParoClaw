# Validation checklist for releases

Record the exact board, flash/PSRAM settings, ESP32 Arduino core, and dependency versions for each release.

## Build checks

- [ ] `arduino-lint` passes for the repository.
- [ ] Compile `examples/ESP32S3_LocalAgent/ESP32S3_LocalAgent.ino` for the documented ESP32-S3 board.
- [ ] Confirm dependencies resolve: ArduinoJson and Adafruit NeoPixel.
- [ ] Confirm library is ESP32-only and unsupported architectures fail with a clear message.

## Hardware checks

- [ ] LittleFS mounts without formatting existing files.
- [ ] Wi-Fi connects and Ollama `/api/chat` returns HTTP 200.
- [ ] Basic question returns a non-empty answer.
- [ ] RGB set/off/blink tools physically work.
- [ ] `rgb_off_then_set` keeps the LED off for the requested bounded interval and then sets the requested color.
- [ ] GPIO input reads LOW when tied to GND and HIGH when tied to 3V3.
- [ ] GPIO output readback is labelled as output readback, not an external input measurement.
- [ ] Disallowed GPIO and invalid arguments are rejected.
- [ ] ADC and PWM mode transitions behave as documented.
- [ ] Memory survives a normal reset and can retrieve recorded tool results.
- [ ] Simulated/observed empty model final content after a hardware tool produces a deterministic result summary without repeating the tool action.
- [ ] Live hardware question without a tool call does not produce a fabricated board reading.

## Release checks

- [ ] No private credentials, local IP addresses, logs, or build outputs are committed.
- [ ] Update `library.properties` version and `CHANGELOG.md`.
- [ ] Create a Git tag matching `library.properties` version.
- [ ] Run Arduino Lint on the tagged tree before submitting to Library Manager.
