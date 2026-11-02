/*
 * Paroclaw - ESP32-S3 local AI agent library
 * Copyright (C) 2026 Dhruv Kotian
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3 of the License only.
 */
#ifndef PAROCLAW_H
#define PAROCLAW_H

#include <Arduino.h>

#if !defined(ARDUINO_ARCH_ESP32)
#error "Paroclaw currently supports the Espressif ESP32 Arduino core only."
#endif

/** Runtime configuration for the Paroclaw ESP32 agent. */
struct ParoclawConfig {
  const char* wifiSsid;
  const char* wifiPassword;
  /** Full Ollama chat endpoint, e.g. http://192.168.1.10:11434/api/chat */
  const char* ollamaUrl;
  /** Ollama model tag, e.g. gemma4:e4b */
  const char* modelName;
};

/**
 * Paroclaw local AI agent.
 *
 * Current release targets ESP32-S3 and uses the board/pin configuration
 * documented in the project README. Instantiate one Paroclaw object, call
 * begin() once in setup(), and call loop() continuously from Arduino loop().
 *
 * begin() starts Serial at 115200, mounts LittleFS without formatting it,
 * and connects to Wi-Fi. A false return means Wi-Fi did not connect; local
 * serial memory commands remain available while loop() continues running.
 */
class Paroclaw {
 public:
  Paroclaw();

  /** Initialize Paroclaw. Returns true when Wi-Fi connects successfully. */
  bool begin(const ParoclawConfig& config);

  /** Process serial input and agent work. Call frequently from Arduino loop(). */
  void loop();

  /** True after begin() has initialized the serial/agent runtime. */
  bool isStarted() const;

  /** Live Wi-Fi connection state. */
  bool isWiFiConnected() const;

  /** Library semantic version string. */
  static const char* version();

 private:
  bool begun_;
  bool wifiConnected_;
};

#endif  // PAROCLAW_H
