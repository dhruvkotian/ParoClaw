/*
 * Paroclaw ESP32-S3 Local Agent example
 * Copyright (C) 2026 Dhruv Kotian
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Copy this example, replace the Wi-Fi/Ollama values, then upload to an
 * ESP32-S3 board whose pin/partition configuration matches the README.
 */
#include <ParoClaw.h>

// Keep credentials local. Do not commit real passwords or private endpoints.
static const char WIFI_SSID[] = "YOUR_WIFI_SSID";
static const char WIFI_PASSWORD[] = "YOUR_WIFI_PASSWORD";
static const char OLLAMA_URL[] = "http://YOUR_OLLAMA_HOST:11434/api/chat";
static const char MODEL_NAME[] = "gemma4:e4b";

Paroclaw agent;

void setup() {
  ParoclawConfig config;
  config.wifiSsid = WIFI_SSID;
  config.wifiPassword = WIFI_PASSWORD;
  config.ollamaUrl = OLLAMA_URL;
  config.modelName = MODEL_NAME;

  const bool connected = agent.begin(config);
  if (!connected) {
    Serial.println("Paroclaw started without Wi-Fi. Check the network/Ollama config; local memory commands remain available.");
  }
}

void loop() {
  agent.loop();
}
