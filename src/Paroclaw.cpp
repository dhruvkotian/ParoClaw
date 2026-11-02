/*
 * Paroclaw - ESP32-S3 local AI agent library
 * Copyright (C) 2026 Dhruv Kotian
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, version 3 of the License only.
 */
#if !defined(ARDUINO_ARCH_ESP32)
#error "Paroclaw currently supports the Espressif ESP32 Arduino core only."
#endif

#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <Adafruit_NeoPixel.h>
#include <LittleFS.h>
#include <string.h>
#include "ParoClaw.h"


namespace {

// ============================================================
// Paroclaw v0.2.1 - ESP32-S3 local AI agent with persistent memory
// Gemma 4 via Ollama tool calling, with:
// - General conversation
// - Onboard GPIO 48 NeoPixel color/brightness/blink/off/timed sequence
// - Allowlisted digital GPIO mode/read/write with mode-aware reads
// - ADC1 analog reads
// - PWM outputs (Arduino-ESP32 core 3.x LEDC API)
// - Board status reporting
// - Persistent JSONL event log in LittleFS flash
// - AI-accessible memory search, recent events, and storage stats
// ============================================================

// ---------- Onboard RGB NeoPixel ----------
#define RGB_PIN 48
Adafruit_NeoPixel rgb(1, RGB_PIN, NEO_GRB + NEO_KHZ800);

int rgbRed = 0;
int rgbGreen = 0;
int rgbBlue = 0;
int rgbBrightnessPercent = 40;
bool rgbIsOn = false;

// ---------- User configuration (see config.example.h) ----------
const char* WIFI_SSID = nullptr;
const char* WIFI_PASSWORD = nullptr;
const char* OLLAMA_URL = nullptr;
const char* MODEL_NAME = nullptr;

// Kept internal to the library. SearchCandidate was previously supplied by
// a project-local header in the standalone sketch.
struct SearchCandidate {
  String line;
  int score;
  unsigned long ordinal;
};

// ---------- Bounded conversation/tool use ----------
const int MAX_HISTORY_TURNS = 4;
const int MAX_TOOL_ROUNDS = 4;
const int MAX_TOOL_CALLS_PER_PROMPT = 6;

struct ChatTurn {
  String user;
  String assistant;
};
ChatTurn history[MAX_HISTORY_TURNS];
int historyCount = 0;

// ---------- Persistent memory (LittleFS in flash) ----------
// The active log and one rotated archive are kept bounded. This is an
// event log, not an unlimited database or a copy of hidden model reasoning.
const char* MEMORY_LOG_FILE = "/agent_log.jsonl";
const char* MEMORY_ARCHIVE_FILE = "/agent_log_old.jsonl";
const size_t MAX_LOG_FILE_BYTES = 64 * 1024; // 64 KiB active + 64 KiB archive
const size_t MAX_LOG_TEXT_CHARS = 700;
bool memoryFsReady = false;
String bootId;
uint32_t currentPromptLoggedUptime = 0;

// GPIOs made available to the agent. These exclude common ESP32-S3
// restricted pins: strap pins 0/3/45/46, USB 19/20, flash/PSRAM
// pins 26-37, and common JTAG/UART pins 39-44. GPIO48 is reserved
// for the onboard NeoPixel. Verify against your exact dev-board schematic.
const int SAFE_GPIO_PINS[] = {
  1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 21, 38, 47
};
const int SAFE_GPIO_PIN_COUNT = sizeof(SAFE_GPIO_PINS) / sizeof(SAFE_GPIO_PINS[0]);

// Analog reads are limited to ADC1 pins on ESP32-S3, avoiding ADC2/Wi-Fi
// interaction for this first experiment. GPIO3 is deliberately excluded.
const int SAFE_ADC_PINS[] = {1, 2, 4, 5, 6, 7, 8, 9, 10};
const int SAFE_ADC_PIN_COUNT = sizeof(SAFE_ADC_PINS) / sizeof(SAFE_ADC_PINS[0]);

enum PinState : uint8_t {
  PIN_UNKNOWN = 0,
  PIN_INPUT,
  PIN_INPUT_PULLUP,
  PIN_INPUT_PULLDOWN,
  PIN_OUTPUT,
  PIN_PWM
};
uint8_t pinStates[49] = {0};

// ---------- Helpers ----------
int clampInt(int value, int low, int high) {
  if (value < low) return low;
  if (value > high) return high;
  return value;
}

bool isSafeGpio(int pin) {
  for (int i = 0; i < SAFE_GPIO_PIN_COUNT; i++) {
    if (SAFE_GPIO_PINS[i] == pin) return true;
  }
  return false;
}

bool isSafeAdcPin(int pin) {
  for (int i = 0; i < SAFE_ADC_PIN_COUNT; i++) {
    if (SAFE_ADC_PINS[i] == pin) return true;
  }
  return false;
}

String gpioModeName(int pin) {
  if (pin < 0 || pin >= 49) return "invalid";
  switch (pinStates[pin]) {
    case PIN_INPUT: return "input";
    case PIN_INPUT_PULLUP: return "input_pullup";
    case PIN_INPUT_PULLDOWN: return "input_pulldown";
    case PIN_OUTPUT: return "output";
    case PIN_PWM: return "pwm";
    default: return "not_configured";
  }
}

// A lightweight firmware-side guard for direct, live hardware requests.
// This is intentionally conservative: conceptual/how-to questions and
// historical questions should not be forced through a live hardware tool.
bool isWordCharacter(char c) {
  return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_';
}

bool containsWordOrPhrase(const String& value, const char* term) {
  const int termLength = strlen(term);
  int position = value.indexOf(term);
  while (position >= 0) {
    const int endPosition = position + termLength;
    const bool leftBoundary = (position == 0) || !isWordCharacter(value[position - 1]);
    bool rightBoundary = (endPosition >= (int)value.length()) ||
                         !isWordCharacter(value[endPosition]);

    // Accept common compact pin notation such as GPIO4 and pin2.
    if (!rightBoundary &&
        (strcmp(term, "gpio") == 0 || strcmp(term, "pin") == 0) &&
        value[endPosition] >= '0' && value[endPosition] <= '9') {
      rightBoundary = true;
    }

    if (leftBoundary && rightBoundary) return true;
    position = value.indexOf(term, position + 1);
  }
  return false;
}

bool containsAny(const String& value, const char* terms[], size_t count) {
  for (size_t i = 0; i < count; i++) {
    if (containsWordOrPhrase(value, terms[i])) return true;
  }
  return false;
}

bool isLikelyLiveHardwareRequest(const String& prompt) {
  String lower = prompt;
  lower.toLowerCase();

  const char* historicalTerms[] = {
    "earlier", "previous", "last time", "what did i", "what did you",
    "were you able", "did you", "have you already", "history"
  };
  if (containsAny(lower, historicalTerms,
                  sizeof(historicalTerms) / sizeof(historicalTerms[0]))) return false;

  const bool explicitStateQuery =
    lower.indexOf("state of") >= 0 ||
    lower.indexOf("current reading") >= 0 ||
    lower.indexOf("current value") >= 0 ||
    lower.indexOf("current status") >= 0;

  // Do not mistake educational prompts for requests to operate the board.
  if (!explicitStateQuery &&
      (lower.startsWith("how ") || lower.startsWith("explain ") ||
       lower.startsWith("write code") || lower.startsWith("what is a ") ||
       lower.startsWith("what is an ") || lower.startsWith("what is gpio"))) {
    return false;
  }

  const char* hardwareTerms[] = {
    "gpio", "pin", "neopixel", "neo pixel", "rgb", "led", "adc",
    "analog input", "pwm", "board status"
  };
  const char* actionTerms[] = {
    "turn", "switch", "set", "change", "make", "blink", "read",
    "measure", "configure", "write", "drive", "check", "report",
    "show", "state", "high", "low", "output", "input", "enable",
    "disable", "off", "on", "status", "mode", "value", "level",
    "color", "colour", "brightness", "voltage", "current", "lit"
  };

  return containsAny(lower, hardwareTerms,
                     sizeof(hardwareTerms) / sizeof(hardwareTerms[0])) &&
         containsAny(lower, actionTerms,
                     sizeof(actionTerms) / sizeof(actionTerms[0]));
}

bool isHardwareToolName(const String& name) {
  return name.startsWith("rgb_") || name.startsWith("gpio_") ||
         name == "board_status";
}

String allowedPinsText() {
  String out;
  for (int i = 0; i < SAFE_GPIO_PIN_COUNT; i++) {
    if (i) out += ", ";
    out += String(SAFE_GPIO_PINS[i]);
  }
  return out;
}

String allowedAdcPinsText() {
  String out;
  for (int i = 0; i < SAFE_ADC_PIN_COUNT; i++) {
    if (i) out += ", ";
    out += String(SAFE_ADC_PINS[i]);
  }
  return out;
}

// ---------- Persistent memory helpers ----------
String clipText(const String& value, size_t maxChars) {
  if (value.length() <= maxChars) return value;
  return value.substring(0, maxChars) + "...[truncated]";
}

bool appendLogLine(const String& encodedLine) {
  if (!memoryFsReady || encodedLine.length() == 0) return false;

  // Rotate before adding the next line. Keep one previous file so storage
  // is bounded while retaining recent history across many sessions.
  size_t activeSize = 0;
  if (LittleFS.exists(MEMORY_LOG_FILE)) {
    File current = LittleFS.open(MEMORY_LOG_FILE, FILE_READ);
    if (current) {
      activeSize = current.size();
      current.close();
    }
  }

  if (activeSize + encodedLine.length() + 1 > MAX_LOG_FILE_BYTES) {
    LittleFS.remove(MEMORY_ARCHIVE_FILE);
    if (LittleFS.exists(MEMORY_LOG_FILE) &&
        !LittleFS.rename(MEMORY_LOG_FILE, MEMORY_ARCHIVE_FILE)) {
      Serial.println("[MEMORY] Log rotation failed; keeping active log.");
      return false;
    }
  }

  File file = LittleFS.open(MEMORY_LOG_FILE, FILE_APPEND);
  if (!file) {
    Serial.println("[MEMORY] Could not open log for append.");
    return false;
  }
  size_t written = file.println(encodedLine);
  file.flush();
  file.close();
  return written > 0;
}

bool appendLogDocument(DynamicJsonDocument& doc) {
  if (!memoryFsReady) return false;
  String line;
  serializeJson(doc, line);
  return appendLogLine(line);
}

void logEvent(const String& eventType, const String& textValue) {
  if (!memoryFsReady) return;
  DynamicJsonDocument doc(1536);
  uint32_t eventUptime = millis();
  doc["boot_id"] = bootId;
  doc["uptime_ms"] = eventUptime;
  doc["event"] = eventType;
  doc["text"] = clipText(textValue, MAX_LOG_TEXT_CHARS);
  bool saved = appendLogDocument(doc);
  if (!saved) {
    Serial.println("[MEMORY] Event could not be saved.");
    return;
  }
  // Exclude the current question from its own historical-memory search.
  if (eventType == "user_prompt") currentPromptLoggedUptime = eventUptime;
}

void logToolEvent(const String& toolName, JsonObjectConst args,
                  const String& resultText) {
  if (!memoryFsReady) return;
  DynamicJsonDocument doc(2048);
  doc["boot_id"] = bootId;
  doc["uptime_ms"] = millis();
  doc["event"] = "tool";
  doc["tool"] = toolName;

  String argsJson;
  serializeJson(args, argsJson);
  doc["args_json"] = clipText(argsJson, 500);

  // Avoid copying retrieved logs back into the log repeatedly.
  if (toolName == "memory_recent" || toolName == "memory_search") {
    doc["result"] = "Memory retrieval completed; retrieved records are not duplicated in the log.";
  } else {
    doc["result"] = clipText(resultText, 500);
  }
  if (!appendLogDocument(doc)) {
    Serial.println("[MEMORY] Tool event could not be saved.");
  }
}

void collectRecentLines(const char* path, String lines[], int limit, int& used) {
  if (!memoryFsReady || !LittleFS.exists(path)) return;
  File file = LittleFS.open(path, FILE_READ);
  if (!file) return;

  while (file.available()) {
    String line = file.readStringUntil('\n');
    line.trim();
    if (line.length() == 0) continue;

    if (used < limit) {
      lines[used++] = line;
    } else {
      for (int i = 1; i < limit; i++) lines[i - 1] = lines[i];
      lines[limit - 1] = line;
    }
  }
  file.close();
}

String getRecentMemoryText(int count, size_t maxChars) {
  if (!memoryFsReady) return "Persistent memory filesystem is not mounted. Use /formatfs CONFIRM once if this is a new setup.";
  count = clampInt(count, 1, 10);
  String lines[10];
  int used = 0;
  // Read archive first, then active log, so the returned tail is newest.
  collectRecentLines(MEMORY_ARCHIVE_FILE, lines, count, used);
  collectRecentLines(MEMORY_LOG_FILE, lines, count, used);
  if (used == 0) return "Persistent memory log is empty.";

  String result;
  for (int i = 0; i < used; i++) {
    if (result.length() + lines[i].length() + 1 > maxChars) {
      result += "\n[Output truncated to fit memory response limit.]";
      break;
    }
    result += lines[i] + "\n";
  }
  return result;
}

// The search ranks relevant event records instead of relying on a full-phrase
// substring match. It excludes the current prompt and memory-search calls so
// searches do not simply return the question that initiated the search.
const int MAX_QUERY_TOKENS = 8;

bool isSearchStopWord(const String& token) {
  const char* stopWords[] = {
    "the", "a", "an", "my", "your", "previous", "past", "action",
    "actions", "what", "did", "i", "ask", "you", "to", "do", "and",
    "happened", "search", "for", "from", "with", "exact", "keyword",
    "report", "result", "results", "older", "records", "record", "that",
    "how", "can", "please", "me", "about", "of", "in", "on", "was",
    "were", "has", "have", "had", "which", "where", "when", "earlier"
  };
  const int count = sizeof(stopWords) / sizeof(stopWords[0]);
  for (int i = 0; i < count; i++) {
    if (token == stopWords[i]) return true;
  }
  return false;
}

int tokenizeSearchQuery(String query, String tokens[], int maxTokens) {
  query.toLowerCase();
  int count = 0;
  String token;
  for (size_t i = 0; i <= query.length(); i++) {
    char c = (i < query.length()) ? query[i] : ' ';
    bool valid = (c >= 'a' && c <= 'z') ||
                 (c >= '0' && c <= '9') || c == '_';
    if (valid) {
      token += c;
    } else if (token.length() > 0) {
      if (!isSearchStopWord(token) && count < maxTokens) tokens[count++] = token;
      token = "";
    }
    if (count >= maxTokens) break;
  }
  // If the query consisted only of stop words, fall back to a phrase search.
  if (count == 0 && query.length() > 0) tokens[count++] = query;
  return count;
}

bool skipMemorySearchRecord(const String& line) {
  DynamicJsonDocument meta(2048);
  if (deserializeJson(meta, line)) return false;
  String event = meta["event"] | "";
  String tool = meta["tool"] | "";

  // Ignore the exact prompt that launched this request.
  if (event == "user_prompt" &&
      (meta["boot_id"] | String("")) == bootId &&
      (uint32_t)(meta["uptime_ms"] | 0UL) == currentPromptLoggedUptime) {
    return true;
  }

  // Query records tend to contain their own search term. Excluding them avoids
  // self-referential results such as returning the search prompt instead of
  // the original hardware action being sought.
  if (event == "tool" &&
      (tool == "memory_search" || tool == "memory_recent" || tool == "memory_stats")) {
    return true;
  }
  return false;
}

void considerSearchLine(const String& line, const String& queryLower,
                        String queryTokens[], int tokenCount,
                        SearchCandidate candidates[], int limit, int& used,
                        unsigned long ordinal) {
  if (line.length() == 0 || skipMemorySearchRecord(line)) return;

  String lower = line;
  lower.toLowerCase();
  int hits = 0;
  for (int i = 0; i < tokenCount; i++) {
    if (queryTokens[i].length() > 0 && lower.indexOf(queryTokens[i]) >= 0) hits++;
  }
  if (hits == 0) return;

  int score = hits * 10;
  if (queryLower.length() > 0 && lower.indexOf(queryLower) >= 0) score += 8;

  DynamicJsonDocument meta(2048);
  if (!deserializeJson(meta, line)) {
    String event = meta["event"] | "";
    String tool = meta["tool"] | "";
    // Prefer a real hardware action over conversational text mentioning it.
    if (event == "tool" && tool != "memory_search" &&
        tool != "memory_recent" && tool != "memory_stats") score += 5;
    else if (event == "user_prompt") score += 2;
    else if (event == "assistant_reply") score += 1;
  }

  int pos = 0;
  while (pos < used &&
         (candidates[pos].score > score ||
          (candidates[pos].score == score && candidates[pos].ordinal > ordinal))) {
    pos++;
  }
  if (pos >= limit) return;
  if (used < limit) used++;
  for (int i = used - 1; i > pos; i--) candidates[i] = candidates[i - 1];
  candidates[pos].line = line;
  candidates[pos].score = score;
  candidates[pos].ordinal = ordinal;
}

void scanMemoryFile(const char* path, const String& queryLower,
                    String queryTokens[], int tokenCount,
                    SearchCandidate candidates[], int limit, int& used,
                    unsigned long& ordinal) {
  if (!memoryFsReady || !LittleFS.exists(path)) return;
  File file = LittleFS.open(path, FILE_READ);
  if (!file) return;
  while (file.available()) {
    String line = file.readStringUntil('\n');
    line.trim();
    ordinal++;
    considerSearchLine(line, queryLower, queryTokens, tokenCount,
                       candidates, limit, used, ordinal);
  }
  file.close();
}

String searchMemoryText(String query, int maxResults, size_t maxChars) {
  if (!memoryFsReady) return "Persistent memory filesystem is not mounted. Use /formatfs CONFIRM only for a new or intentionally erased filesystem.";
  query.trim();
  if (query.length() == 0) return "Search query was empty.";
  query = clipText(query, 64);
  maxResults = clampInt(maxResults, 1, 5);
  String queryLower = query;
  queryLower.toLowerCase();

  String queryTokens[MAX_QUERY_TOKENS];
  int tokenCount = tokenizeSearchQuery(query, queryTokens, MAX_QUERY_TOKENS);
  SearchCandidate candidates[5];
  int used = 0;
  unsigned long ordinal = 0;

  // Archive is older than active log. Later records win ties in relevance.
  scanMemoryFile(MEMORY_ARCHIVE_FILE, queryLower, queryTokens, tokenCount,
                 candidates, maxResults, used, ordinal);
  scanMemoryFile(MEMORY_LOG_FILE, queryLower, queryTokens, tokenCount,
                 candidates, maxResults, used, ordinal);

  if (used == 0) return "No relevant persistent memory records found for: " + query;

  String result = "Relevant persistent records for query: '" + query + "'\n";
  for (int i = 0; i < used; i++) {
    String entry = "[relevance=" + String(candidates[i].score) + "] " + candidates[i].line + "\n";
    if (result.length() + entry.length() > maxChars) {
      result += "[Output truncated to fit memory response limit.]\n";
      break;
    }
    result += entry;
  }
  return result;
}

String memoryStatsText() {
  if (!memoryFsReady) return "Persistent memory filesystem is not mounted. Choose a partition scheme with a filesystem partition and run /formatfs CONFIRM once.";
  size_t active = 0, archive = 0;
  if (LittleFS.exists(MEMORY_LOG_FILE)) {
    File f = LittleFS.open(MEMORY_LOG_FILE, FILE_READ);
    if (f) { active = f.size(); f.close(); }
  }
  if (LittleFS.exists(MEMORY_ARCHIVE_FILE)) {
    File f = LittleFS.open(MEMORY_ARCHIVE_FILE, FILE_READ);
    if (f) { archive = f.size(); f.close(); }
  }
  return "LittleFS total_bytes=" + String(LittleFS.totalBytes()) +
         ", used_bytes=" + String(LittleFS.usedBytes()) +
         ", active_log_bytes=" + String(active) +
         ", archive_log_bytes=" + String(archive) +
         ", max_active_log_bytes=" + String((unsigned long)MAX_LOG_FILE_BYTES) +
         ", max_retained_log_bytes=" + String((unsigned long)(2 * MAX_LOG_FILE_BYTES)) +
         ", boot_id=" + bootId + ". Log records contain prompts, final replies, tool names/arguments/results, and uptime; no wall-clock sync is configured.";
}

bool formatMemoryFilesystem() {
  if (memoryFsReady) {
    LittleFS.end();
    memoryFsReady = false;
  }
  // Explicitly invoked only by the serial command /formatfs CONFIRM.
  if (!LittleFS.format()) return false;
  memoryFsReady = LittleFS.begin(false);
  if (memoryFsReady) {
    logEvent("system", "Persistent memory filesystem formatted by user command.");
  }
  return memoryFsReady;
}

bool clearPersistentLogs() {
  if (!memoryFsReady) return false;
  bool ok1 = !LittleFS.exists(MEMORY_LOG_FILE) || LittleFS.remove(MEMORY_LOG_FILE);
  bool ok2 = !LittleFS.exists(MEMORY_ARCHIVE_FILE) || LittleFS.remove(MEMORY_ARCHIVE_FILE);
  if (ok1 && ok2) logEvent("system", "Persistent logs cleared by explicit serial command.");
  return ok1 && ok2;
}

void printPersistentLogs() {
  String records = getRecentMemoryText(10, 12000);
  Serial.println("\n--- PERSISTENT MEMORY (recent events) ---");
  Serial.println(records);
  Serial.println("--- END PERSISTENT MEMORY ---\n");
}

// ---------- RGB functions ----------
void applyRgb() {
  int r = rgbRed * rgbBrightnessPercent / 100;
  int g = rgbGreen * rgbBrightnessPercent / 100;
  int b = rgbBlue * rgbBrightnessPercent / 100;
  rgb.setPixelColor(0, rgb.Color(r, g, b));
  rgb.show();
  rgbIsOn = (r != 0 || g != 0 || b != 0);
}

void setRgbColor(int red, int green, int blue, int brightness) {
  rgbRed = clampInt(red, 0, 255);
  rgbGreen = clampInt(green, 0, 255);
  rgbBlue = clampInt(blue, 0, 255);
  rgbBrightnessPercent = clampInt(brightness, 0, 100);
  applyRgb();
}

void turnRgbOff() {
  rgb.setPixelColor(0, 0, 0, 0);
  rgb.show();
  rgbIsOn = false;
}

String blinkRgb(int red, int green, int blue, int brightness,
                int count, int onMs, int offMs) {
  count = clampInt(count, 1, 10);
  onMs = clampInt(onMs, 50, 1000);
  offMs = clampInt(offMs, 50, 1000);
  brightness = clampInt(brightness, 0, 100);
  red = clampInt(red, 0, 255);
  green = clampInt(green, 0, 255);
  blue = clampInt(blue, 0, 255);

  for (int i = 0; i < count; i++) {
    setRgbColor(red, green, blue, brightness);
    delay(onMs);
    turnRgbOff();
    delay(offMs);
  }
  return "RGB blink completed: " + String(count) + " cycle(s). LED is now off.";
}

// Turn the NeoPixel off for a bounded interval, then set its next color.
// This uses a synchronous delay and blocks the agent loop for at most 5 s.
String rgbOffThenSet(int red, int green, int blue, int brightness, int offMs) {
  red = clampInt(red, 0, 255);
  green = clampInt(green, 0, 255);
  blue = clampInt(blue, 0, 255);
  brightness = clampInt(brightness, 0, 100);
  offMs = clampInt(offMs, 0, 5000);

  turnRgbOff();
  if (offMs > 0) delay((uint32_t)offMs);
  setRgbColor(red, green, blue, brightness);

  return "RGB sequence completed. LED remained off for " + String(offMs) +
         " ms, then was set to red=" + String(rgbRed) +
         ", green=" + String(rgbGreen) +
         ", blue=" + String(rgbBlue) +
         ", brightness_percent=" + String(rgbBrightnessPercent) +
         ", currently_lit=" + String(rgbIsOn ? "true" : "false") + ".";
}

// ---------- Actual tool implementations ----------
String executeTool(const String& name, JsonObjectConst args) {
  if (name == "rgb_set_color") {
    int red = args["red"] | 0;
    int green = args["green"] | 0;
    int blue = args["blue"] | 0;
    int brightness = args["brightness"] | 40;
    setRgbColor(red, green, blue, brightness);
    return "RGB LED set. red=" + String(rgbRed) +
           ", green=" + String(rgbGreen) +
           ", blue=" + String(rgbBlue) +
           ", brightness_percent=" + String(rgbBrightnessPercent) +
           ", currently_lit=" + String(rgbIsOn ? "true" : "false");
  }

  if (name == "rgb_off") {
    turnRgbOff();
    return "RGB LED turned off.";
  }

  if (name == "rgb_off_then_set") {
    int red = args["red"] | 0;
    int green = args["green"] | 0;
    int blue = args["blue"] | 0;
    int brightness = args["brightness"] | 40;
    int offMs = args["off_ms"] | 2000;
    return rgbOffThenSet(red, green, blue, brightness, offMs);
  }

  if (name == "rgb_blink") {
    int red = args["red"] | 0;
    int green = args["green"] | 180;
    int blue = args["blue"] | 0;
    int brightness = args["brightness"] | 40;
    int count = args["count"] | 3;
    int onMs = args["on_ms"] | 250;
    int offMs = args["off_ms"] | 250;
    String result = blinkRgb(red, green, blue, brightness, count, onMs, offMs);
    Serial.println("[TOOL] " + result);
    return result;
  }

  if (name == "gpio_set_mode") {
    int pin = args["pin"] | -1;
    String mode = args["mode"] | "";
    if (!isSafeGpio(pin)) {
      return "Rejected: GPIO not in allowlist. Allowed GPIOs: " + allowedPinsText();
    }
    if (mode != "input" && mode != "input_pullup" &&
        mode != "input_pulldown" && mode != "output") {
      return "Rejected: mode must be input, input_pullup, input_pulldown, or output.";
    }

    // Detach an existing LEDC channel before switching away from PWM.
    if (pinStates[pin] == PIN_PWM) ledcDetach(pin);

    if (mode == "input") {
      pinMode(pin, INPUT);
      pinStates[pin] = PIN_INPUT;
    } else if (mode == "input_pullup") {
      pinMode(pin, INPUT_PULLUP);
      pinStates[pin] = PIN_INPUT_PULLUP;
    } else if (mode == "input_pulldown") {
      pinMode(pin, INPUT_PULLDOWN);
      pinStates[pin] = PIN_INPUT_PULLDOWN;
    } else {
      pinMode(pin, OUTPUT);
      digitalWrite(pin, LOW);
      pinStates[pin] = PIN_OUTPUT;
    }

    String result = "GPIO " + String(pin) + " configured as " + mode + ".";
    if (mode == "output") result += " Output initialized LOW.";
    return result;
  }

  if (name == "gpio_write") {
    int pin = args["pin"] | -1;
    int value = args["value"] | -1;
    if (!isSafeGpio(pin)) {
      return "Rejected: GPIO not in allowlist. Allowed GPIOs: " + allowedPinsText();
    }
    if (value != 0 && value != 1) return "Rejected: value must be 0 or 1.";
    if (pinStates[pin] == PIN_PWM) ledcDetach(pin);
    pinMode(pin, OUTPUT);
    digitalWrite(pin, value ? HIGH : LOW);
    pinStates[pin] = PIN_OUTPUT;
    return "GPIO " + String(pin) + " output set to " + (value ? "HIGH (1)" : "LOW (0)") + ".";
  }

  if (name == "gpio_read") {
    int pin = args["pin"] | -1;
    if (!isSafeGpio(pin)) {
      return "Rejected: GPIO not in allowlist. Allowed GPIOs: " + allowedPinsText();
    }
    if (pinStates[pin] == PIN_UNKNOWN) {
      pinMode(pin, INPUT);
      pinStates[pin] = PIN_INPUT;
    }
    if (pinStates[pin] == PIN_PWM) {
      return "Rejected: GPIO " + String(pin) +
             " is configured for PWM. Configure it as an input before measuring an external digital signal.";
    }

    int value = digitalRead(pin);
    String level = value ? "HIGH (1)" : "LOW (0)";
    String mode = gpioModeName(pin);

    if (pinStates[pin] == PIN_OUTPUT) {
      return "GPIO " + String(pin) + " digital readback is " + level +
             ". Current configured mode: output. This is output-pin readback, not an external input measurement.";
    }

    String result = "GPIO " + String(pin) + " reads " + level +
                    ". Current configured mode: " + mode +
                    ". This is a digital input sample.";
    if (pinStates[pin] == PIN_INPUT) {
      result += " An unconnected input may float; use a defined external level or an internal pull mode.";
    } else if (pinStates[pin] == PIN_INPUT_PULLUP) {
      result += " Internal pull-up is enabled.";
    } else if (pinStates[pin] == PIN_INPUT_PULLDOWN) {
      result += " Internal pull-down is enabled.";
    }
    return result;
  }

  if (name == "gpio_analog_read") {
    int pin = args["pin"] | -1;
    if (!isSafeAdcPin(pin)) {
      return "Rejected: ADC reads are allowed only on ADC1 GPIOs: " + allowedAdcPinsText();
    }
    if (pinStates[pin] == PIN_OUTPUT || pinStates[pin] == PIN_PWM) {
      return "Rejected: GPIO " + String(pin) +
             " is configured as " + gpioModeName(pin) +
             ". Explicitly configure it as an input before taking an ADC measurement.";
    }
    if (pinStates[pin] == PIN_UNKNOWN ||
        pinStates[pin] == PIN_INPUT_PULLUP ||
        pinStates[pin] == PIN_INPUT_PULLDOWN) {
      pinMode(pin, INPUT);
      pinStates[pin] = PIN_INPUT;
    }
    int raw = analogRead(pin);
    uint32_t millivolts = analogReadMilliVolts(pin);
    return "ADC read on GPIO " + String(pin) + ": raw=" + String(raw) +
           " (nominal 12-bit range 0..4095), calibrated_mV=" + String(millivolts) +
           ". An unconnected pin may float; this is a raw electrical measurement, not a sensor interpretation.";
  }

  if (name == "gpio_pwm") {
    int pin = args["pin"] | -1;
    int duty = args["duty"] | 0;
    int frequency = args["frequency"] | 1000;
    if (!isSafeGpio(pin)) {
      return "Rejected: GPIO not in allowlist. Allowed GPIOs: " + allowedPinsText();
    }
    duty = clampInt(duty, 0, 255);
    frequency = clampInt(frequency, 100, 10000);

    bool attached = false;
    if (pinStates[pin] == PIN_PWM) {
      attached = (ledcChangeFrequency(pin, (uint32_t)frequency, 8) != 0);
    } else {
      attached = ledcAttach((uint8_t)pin, (uint32_t)frequency, 8);
    }
    if (!attached) {
      return "PWM setup failed on GPIO " + String(pin) +
             ". Ensure Arduino-ESP32 core 3.x is installed and the pin is available.";
    }
    bool written = ledcWrite((uint8_t)pin, (uint32_t)duty);
    if (!written) return "PWM was attached but writing duty failed on GPIO " + String(pin) + ".";
    pinStates[pin] = PIN_PWM;
    return "PWM configured on GPIO " + String(pin) + ": duty=" + String(duty) +
           "/255, frequency=" + String(frequency) + " Hz.";
  }

  if (name == "board_status") {
    String result = "firmware=Paroclaw_v0.2.1, model=" + String(MODEL_NAME) +
      ", ESP_chip=" + String(ESP.getChipModel()) +
      ", revision=" + String(ESP.getChipRevision()) +
      ", CPU_MHz=" + String(ESP.getCpuFreqMHz()) +
      ", free_heap_bytes=" + String(ESP.getFreeHeap()) +
      ", PSRAM_bytes=" + String(ESP.getPsramSize()) +
      ", uptime_ms=" + String(millis()) +
      ", WiFi_connected=" + String(WiFi.status() == WL_CONNECTED ? "true" : "false") +
      ", WiFi_RSSI_dBm=" + String(WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0) +
      ", ESP32_IP=" + WiFi.localIP().toString() +
      ", RGB_on=" + String(rgbIsOn ? "true" : "false") +
      ", RGB_RGB=" + String(rgbRed) + "," + String(rgbGreen) + "," + String(rgbBlue) +
      ", RGB_brightness_percent=" + String(rgbBrightnessPercent) +
      ", allowed_GPIOs=" + allowedPinsText() +
      ", ADC1_GPIOs=" + allowedAdcPinsText();
    return result;
  }

  if (name == "memory_recent") {
    int count = args["count"] | 5;
    return getRecentMemoryText(clampInt(count, 1, 5), 5000);
  }

  if (name == "memory_search") {
    String query = args["query"] | "";
    int maxResults = args["max_results"] | 3;
    return searchMemoryText(query, maxResults, 5000);
  }

  if (name == "memory_stats") {
    return memoryStatsText();
  }

  return "Rejected: unknown tool name. No action executed.";
}

// ---------- Tool schema builder for Ollama ----------
void addTools(JsonArray tools) {
  // rgb_set_color
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function");
    f["name"] = "rgb_set_color";
    f["description"] = "Set onboard GPIO48 NeoPixel color. red, green, blue are 0..255. Always provide brightness 0..100 percent: use 100 for full/maximum brightness, the requested numeric value for phrases such as 'brightness 50' or '50 percent', and 40 when the user gives no brightness.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("red"); x["type"] = "integer"; x["description"] = "Red channel 0..255";
    x = props.createNestedObject("green"); x["type"] = "integer"; x["description"] = "Green channel 0..255";
    x = props.createNestedObject("blue"); x["type"] = "integer"; x["description"] = "Blue channel 0..255";
    x = props.createNestedObject("brightness"); x["type"] = "integer"; x["description"] = "Brightness percent 0..100; default 40";
    JsonArray req = p.createNestedArray("required"); req.add("red"); req.add("green"); req.add("blue"); req.add("brightness");
  }

  // rgb_off
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "rgb_off";
    f["description"] = "Turn the onboard GPIO48 RGB NeoPixel off.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    p.createNestedObject("properties");
  }

  // rgb_off_then_set
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function");
    f["name"] = "rgb_off_then_set";
    f["description"] = "Turn the onboard NeoPixel off for off_ms milliseconds, then set the requested color. Use this for explicit off/wait/then-on sequences. off_ms is clamped to 0..5000 ms; this is synchronous and blocks the agent while waiting. Full brightness is 100 percent.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("red"); x["type"] = "integer"; x["description"] = "Red channel 0..255";
    x = props.createNestedObject("green"); x["type"] = "integer"; x["description"] = "Green channel 0..255";
    x = props.createNestedObject("blue"); x["type"] = "integer"; x["description"] = "Blue channel 0..255";
    x = props.createNestedObject("brightness"); x["type"] = "integer"; x["description"] = "Brightness percent 0..100; default 40";
    x = props.createNestedObject("off_ms"); x["type"] = "integer"; x["description"] = "How long the LED remains off, milliseconds; maximum 5000";
    JsonArray req = p.createNestedArray("required");
    req.add("red"); req.add("green"); req.add("blue"); req.add("brightness"); req.add("off_ms");
  }

  // rgb_blink
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "rgb_blink";
    f["description"] = "Blink the onboard RGB NeoPixel. Count is limited to 1..10, on_ms/off_ms are limited to 50..1000 ms. Defaults: green, 3 blinks, 250 ms intervals, 40 percent brightness.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("red"); x["type"] = "integer";
    x = props.createNestedObject("green"); x["type"] = "integer";
    x = props.createNestedObject("blue"); x["type"] = "integer";
    x = props.createNestedObject("brightness"); x["type"] = "integer";
    x = props.createNestedObject("count"); x["type"] = "integer"; x["description"] = "Number of blink cycles, 1..10";
    x = props.createNestedObject("on_ms"); x["type"] = "integer"; x["description"] = "On duration in ms, 50..1000";
    x = props.createNestedObject("off_ms"); x["type"] = "integer"; x["description"] = "Off duration in ms, 50..1000";
  }

  // gpio_set_mode
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "gpio_set_mode";
    f["description"] = "Configure an allowlisted ESP32-S3 GPIO as input, input_pullup, input_pulldown, or output. Output mode initializes the pin LOW.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("pin"); x["type"] = "integer"; x["description"] = "Allowed GPIO number, excluding GPIO48 NeoPixel";
    x = props.createNestedObject("mode"); x["type"] = "string";
    JsonArray modes = x.createNestedArray("enum"); modes.add("input"); modes.add("input_pullup"); modes.add("input_pulldown"); modes.add("output");
    JsonArray req = p.createNestedArray("required"); req.add("pin"); req.add("mode");
  }

  // gpio_write
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "gpio_write";
    f["description"] = "Set an allowlisted GPIO output HIGH (1) or LOW (0). Automatically configures the pin as output.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("pin"); x["type"] = "integer";
    x = props.createNestedObject("value"); x["type"] = "integer"; x["description"] = "Only 0 or 1";
    JsonArray req = p.createNestedArray("required"); req.add("pin"); req.add("value");
  }

  // gpio_read
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "gpio_read";
    f["description"] = "Read the digital state of an allowlisted GPIO. Unconnected inputs may float.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("pin"); x["type"] = "integer";
    JsonArray req = p.createNestedArray("required"); req.add("pin");
  }

  // gpio_analog_read
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "gpio_analog_read";
    f["description"] = "Read raw ADC and calibrated millivolts from ADC1 GPIOs only: 1,2,4,5,6,7,8,9,10. Unconnected pins float.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("pin"); x["type"] = "integer";
    JsonArray req = p.createNestedArray("required"); req.add("pin");
  }

  // gpio_pwm
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "gpio_pwm";
    f["description"] = "Configure PWM on an allowlisted GPIO using LEDC. Duty 0..255, frequency 100..10000 Hz. Requires Arduino-ESP32 core 3.x.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("pin"); x["type"] = "integer";
    x = props.createNestedObject("duty"); x["type"] = "integer"; x["description"] = "Duty cycle 0..255";
    x = props.createNestedObject("frequency"); x["type"] = "integer"; x["description"] = "PWM frequency in Hz, 100..10000";
    JsonArray req = p.createNestedArray("required"); req.add("pin"); req.add("duty");
  }

  // board_status
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "board_status";
    f["description"] = "Report ESP32-S3 model, CPU frequency, free heap, PSRAM size, uptime, Wi-Fi status/RSSI/IP, RGB status, and the GPIO allowlist.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    p.createNestedObject("properties");
  }

  // memory_recent
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "memory_recent";
    f["description"] = "Retrieve recent persistent event-log records across reboots. Use when asked what happened earlier or which actions were performed. Count 1..5.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("count"); x["type"] = "integer"; x["description"] = "Number of recent records, 1..5; default 5";
  }

  // memory_search
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "memory_search";
    f["description"] = "Case-insensitive substring search across persistent logs, including user prompts, assistant replies, hardware tool calls, arguments and results. Use to recall past actions or facts; max_results 1..5.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    JsonObject props = p.createNestedObject("properties");
    JsonObject x = props.createNestedObject("query"); x["type"] = "string"; x["description"] = "Keyword or phrase to search for";
    x = props.createNestedObject("max_results"); x["type"] = "integer"; x["description"] = "Maximum matches, 1..5; default 3";
    JsonArray req = p.createNestedArray("required"); req.add("query");
  }

  // memory_stats
  {
    JsonObject t = tools.createNestedObject(); t["type"] = "function";
    JsonObject f = t.createNestedObject("function"); f["name"] = "memory_stats";
    f["description"] = "Report persistent-memory filesystem capacity, current log sizes, retention limit and boot ID.";
    JsonObject p = f.createNestedObject("parameters"); p["type"] = "object";
    p.createNestedObject("properties");
  }
}

// ---------- Conversation history ----------
void saveTurn(const String& userText, const String& assistantText) {
  if (historyCount >= MAX_HISTORY_TURNS) {
    for (int i = 1; i < MAX_HISTORY_TURNS; i++) history[i - 1] = history[i];
    historyCount = MAX_HISTORY_TURNS - 1;
  }
  history[historyCount].user = userText;
  history[historyCount].assistant = assistantText;
  historyCount++;
}

void printHistory() {
  if (historyCount == 0) {
    Serial.println("Conversation history is empty.");
    return;
  }
  Serial.println("\n--- SAVED CONVERSATION ---");
  for (int i = 0; i < historyCount; i++) {
    Serial.println("You: " + history[i].user);
    Serial.println("Gemma: " + history[i].assistant);
    Serial.println();
  }
  Serial.println("--- END HISTORY ---\n");
}

// ---------- Ask Gemma and execute tool calls ----------
void askGemma(const String& prompt) {
  DynamicJsonDocument conversationDoc(32768);
  JsonArray conversationMessages = conversationDoc.createNestedArray("messages");

  JsonObject systemMessage = conversationMessages.createNestedObject();
  systemMessage["role"] = "system";
  systemMessage["content"] =
    "You are a general-purpose assistant and an AI agent connected to an ESP32-S3 development board. "
    "Answer technical questions normally; you are not restricted to LED topics. "
    "You may use the provided tools to control the onboard RGB NeoPixel, configure and read approved GPIOs, "
    "read ADC1 inputs, set PWM, and inspect board status. The real tools execute hardware operations. "
    "For a requested sequence that turns the RGB LED off, waits, then changes its color, use rgb_off_then_set; "
    "do not approximate a timed sequence with separate immediate tool calls. "
    "When the user clearly requests a physical action or live board measurement, call the appropriate matching tool(s), "
    "then explain only what the tool results confirm. Never answer a live GPIO/ADC/board-state question from memory or inference. "
    "Never claim an operation succeeded unless a tool result confirms it. "
    "For ordinary questions, explanations, code requests, or hypothetical discussion, answer normally without acting. "
    "For RGB brightness, interpret 'full brightness' or 'maximum brightness' as 100, an explicit percentage or numeric brightness as that value from 0 to 100, and use 40 only when brightness is not specified. Always include the brightness argument in rgb_set_color calls. "
    "Available general-purpose GPIO allowlist: 1,2,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,21,38,47. "
    "ADC1 analog-read pins: 1,2,4,5,6,7,8,9,10. GPIO48 is reserved for the onboard NeoPixel and is controlled only by RGB tools. "
    "Do not attempt to control GPIOs outside the allowlist. Pins not connected to circuits may float, so do not describe floating values as meaningful sensor data. "
    "Do not claim to have access to unspecified peripherals. Hardware actions must use the tools, never merely claim or fabricate results. "
    "You cannot upload firmware, execute arbitrary C++ on the board, modify Wi-Fi settings, or reboot the device through these tools. "
    "Persistent memory is available through memory_search, memory_recent, and memory_stats. "
    "For historical questions, call memory_search with a SHORT query containing one or two distinctive keywords, not the entire natural-language question. Use max_results=5 for broad recall and max_results=1 only for a unique exact term. "
    "For past hardware actions, search a concrete colour, device name, or tool name such as rgb_set_color. Memory search excludes the current prompt and memory-search tool records, and ranks actual hardware-action records above conversational mentions. "
    "Read the returned JSONL evidence before answering. If results contain action tool arguments and results, report those accurately; if no relevant records are returned, try one or two simpler keywords or memory_recent before concluding no memory exists. Never invent recalled events. "
    "The persistent log records user prompts, final answers, tool arguments/results, and uptime/boot ID; it does not record private hidden reasoning. "
    "For complex requests, you may call multiple tools. Keep replies clear and moderately concise.";

  for (int i = 0; i < historyCount; i++) {
    JsonObject u = conversationMessages.createNestedObject();
    u["role"] = "user";
    u["content"] = history[i].user;
    JsonObject a = conversationMessages.createNestedObject();
    a["role"] = "assistant";
    a["content"] = history[i].assistant;
  }

  JsonObject currentUser = conversationMessages.createNestedObject();
  currentUser["role"] = "user";
  currentUser["content"] = prompt;

  String finalAnswer;
  int totalToolCalls = 0;
  bool hardwareToolExecuted = false;
  String executedToolResults;
  bool hardwareRetryPrompted = false;
  const bool liveHardwareRequest = isLikelyLiveHardwareRequest(prompt);

  for (int round = 0; round < MAX_TOOL_ROUNDS; round++) {
    DynamicJsonDocument requestDoc(32768);
    requestDoc["model"] = MODEL_NAME;
    requestDoc["stream"] = false;
    requestDoc["think"] = false;

    JsonArray requestMessages = requestDoc.createNestedArray("messages");
    for (JsonVariant message : conversationMessages) requestMessages.add(message);

    JsonArray tools = requestDoc.createNestedArray("tools");
    addTools(tools);

    String payload;
    serializeJson(requestDoc, payload);

    HTTPClient http;
    http.setConnectTimeout(10000);
    http.setTimeout(120000);
    if (!http.begin(OLLAMA_URL)) {
      Serial.println("Could not initialize HTTP client.");
      return;
    }
    http.addHeader("Content-Type", "application/json");

    Serial.printf("\nContacting Gemma (round %d)...\n", round + 1);
    unsigned long startTime = millis();
    int httpCode = http.POST(payload);
    String response = (httpCode > 0) ? http.getString() : "";
    http.end();

    Serial.printf("HTTP status: %d | round-trip: %lu ms\n", httpCode, millis() - startTime);
    if (httpCode < 200 || httpCode >= 300) {
      Serial.println("Ollama request failed:");
      Serial.println(response);
      logEvent("http_error", "Ollama HTTP failure code=" + String(httpCode) + ": " + response);
      return;
    }

    DynamicJsonDocument responseDoc(24576);
    DeserializationError parseError = deserializeJson(responseDoc, response);
    if (parseError) {
      Serial.print("Failed to parse Ollama response: ");
      Serial.println(parseError.c_str());
      Serial.println(response);
      logEvent("parse_error", String("Failed to parse Ollama response: ") + parseError.c_str());
      return;
    }

    JsonObject message = responseDoc["message"].as<JsonObject>();
    JsonArray toolCalls = message["tool_calls"].as<JsonArray>();

    if (toolCalls.size() > 0) {
      // Preserve the assistant tool-call message in this request's context.
      JsonObject savedAssistant = conversationMessages.createNestedObject();
      savedAssistant["role"] = "assistant";
      savedAssistant["content"] = message["content"] | "";
      JsonArray savedCalls = savedAssistant.createNestedArray("tool_calls");
      for (JsonVariant call : toolCalls) savedCalls.add(call);

      for (JsonVariant callVariant : toolCalls) {
        if (totalToolCalls >= MAX_TOOL_CALLS_PER_PROMPT) {
          JsonObject limitMessage = conversationMessages.createNestedObject();
          limitMessage["role"] = "tool";
          limitMessage["tool_name"] = "tool_limit";
          limitMessage["content"] = "Tool-call limit reached; no further tool calls executed.";
          Serial.println("[AGENT] Tool-call limit reached.");
          break;
        }

        JsonObject call = callVariant.as<JsonObject>();
        JsonObject fn = call["function"].as<JsonObject>();
        String toolName = fn["name"] | "";
        JsonObjectConst args = fn["arguments"].as<JsonObjectConst>();
        totalToolCalls++;
        if (isHardwareToolName(toolName)) hardwareToolExecuted = true;

        Serial.println("[AGENT TOOL] " + toolName);
        String toolResult = executeTool(toolName, args);
        Serial.println("[TOOL RESULT] " + toolResult);
        logToolEvent(toolName, args, toolResult);
        if (isHardwareToolName(toolName)) {
          if (executedToolResults.length() > 0) executedToolResults += "\n";
          executedToolResults += toolName + ": " + toolResult;
          if (executedToolResults.length() > 1800) {
            executedToolResults = executedToolResults.substring(executedToolResults.length() - 1800);
          }
        }

        JsonObject toolMessage = conversationMessages.createNestedObject();
        toolMessage["role"] = "tool";
        toolMessage["tool_name"] = toolName;
        toolMessage["content"] = toolResult;
      }
      // Ask Gemma to interpret the tool result(s), or call another tool.
      continue;
    }

    finalAnswer = message["content"] | "";

    // Gemma occasionally answers live hardware questions without calling a
    // tool. Give it one explicit retry, then fail closed rather than showing
    // an unverified reading/action as though it came from the board.
    if (liveHardwareRequest && !hardwareToolExecuted) {
      if (!hardwareRetryPrompted && round + 1 < MAX_TOOL_ROUNDS) {
        JsonObject priorAssistant = conversationMessages.createNestedObject();
        priorAssistant["role"] = "assistant";
        priorAssistant["content"] = finalAnswer;

        JsonObject retryMessage = conversationMessages.createNestedObject();
        retryMessage["role"] = "user";
        retryMessage["content"] =
          "Firmware validation: your previous response did not execute a live hardware tool. "
          "The original request requires a real board action or measurement: '" + prompt + "'. "
          "Call the matching available hardware tool now. Do not answer from memory, previous context, or assumptions. "
          "If the requested operation is unsupported, say that no hardware operation was performed.";

        hardwareRetryPrompted = true;
        Serial.println("[AGENT GUARD] No hardware tool was called. Requesting one tool-backed retry.");
        continue;
      }

      finalAnswer = "I did not execute a hardware tool for this request, so I cannot confirm a live board state or claim that a physical action occurred. Please retry with a direct hardware instruction.";
      Serial.println("[AGENT GUARD] No live hardware tool executed; unverified response suppressed.");
      logEvent("agent_guard", "Suppressed unverified live-hardware response. Prompt=" + prompt);
      Serial.println("\n--- PAROCLAW ---");
      Serial.println(finalAnswer);
      Serial.println("----------------");
      Serial.printf("Total tool calls executed: %d\n", totalToolCalls);
      logEvent("assistant_reply", finalAnswer);
      saveTurn(prompt, finalAnswer);
      return;
    }

    if (finalAnswer.length() == 0) {
      Serial.println("Gemma returned an empty response:");
      Serial.println(response);
      logEvent("empty_response", response);

      if (hardwareToolExecuted && executedToolResults.length() > 0) {
        // The hardware operation has already run. Do not call the model again
        // with tools enabled, because it could repeat a non-idempotent action.
        // Report the exact firmware-returned results deterministically.
        finalAnswer = "Gemma returned an empty final response. The ESP32 tool result(s) were:\n" +
                      executedToolResults +
                      "\nNo hardware action was repeated to generate this fallback.";
        Serial.println("[AGENT] Generated deterministic fallback from completed tool results.");
      } else {
        finalAnswer = "Gemma returned an empty response. No final answer was generated.";
      }
    }

    Serial.println("\n--- PAROCLAW ---");
    Serial.println(finalAnswer);
    Serial.println("----------------");
    Serial.printf("Total tool calls executed: %d\n", totalToolCalls);
    logEvent("assistant_reply", finalAnswer);
    saveTurn(prompt, finalAnswer);
    return;
  }

  Serial.println("Agent stopped after maximum tool rounds. Some requested operations may have run; inspect the logs above.");
}

// ---------- Setup ----------
bool initializeParoclawAgent() {
  rgb.begin();
  rgb.setBrightness(255); // Brightness is scaled manually in applyRgb().
  rgb.clear();
  rgb.show();

  bootId = String((uint32_t)esp_random(), HEX);
  Serial.println("\nParoclaw v0.2.1 - ESP32-S3 local AI agent with persistent memory");
  Serial.println("Local AI chat + verified hardware tools + persistent memory");

  // Do not auto-format on boot: an unexpected mount failure must not erase logs.
  memoryFsReady = LittleFS.begin(false);
  if (memoryFsReady) {
    Serial.println("[MEMORY] LittleFS mounted.");
    Serial.println("[MEMORY] " + memoryStatsText());
    logEvent("system", "Paroclaw v0.2.1 boot. boot_id=" + bootId);
  } else {
    Serial.println("[MEMORY] LittleFS not mounted. If this is first use, select a partition scheme with a SPIFFS/LittleFS data partition, then enter /formatfs CONFIRM once.");
  }

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("Connecting to Wi-Fi");
  unsigned long startTime = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startTime < 20000) {
    delay(500);
    Serial.print(".");
  }
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("\nWi-Fi connection failed. Local memory commands remain available.");
    return false;
  }

  Serial.println("\nWi-Fi connected.");
  Serial.print("ESP32 IP: "); Serial.println(WiFi.localIP());
  Serial.print("Model: "); Serial.println(MODEL_NAME);
  Serial.println("\nType a natural-language prompt and press Enter.");
  Serial.println("Local commands: /clear, /history, /logs, /find <word>, /memstats, /clearlogs CONFIRM, /formatfs CONFIRM, /help");
  if (memoryFsReady) logEvent("system", "Wi-Fi connected. IP=" + WiFi.localIP().toString());
  return true;
}

// ---------- Main loop ----------
void processParoclawLoop() {
  // Local memory commands remain available even if Wi-Fi or Ollama is down.
  if (Serial.available() > 0) {
    String prompt = Serial.readStringUntil('\n');
    prompt.trim();
    if (prompt.length() == 0) return;

    if (prompt.equalsIgnoreCase("/clear")) {
      historyCount = 0;
      Serial.println("Volatile conversation context cleared. Persistent log is unchanged.");
      return;
    }
    if (prompt.equalsIgnoreCase("/history")) {
      printHistory();
      return;
    }
    if (prompt.equalsIgnoreCase("/logs")) {
      printPersistentLogs();
      return;
    }
    if (prompt.equalsIgnoreCase("/memstats")) {
      Serial.println(memoryStatsText());
      return;
    }
    if (prompt.startsWith("/find ")) {
      String query = prompt.substring(6);
      Serial.println(searchMemoryText(query, 5, 12000));
      return;
    }
    if (prompt.equalsIgnoreCase("/clearlogs CONFIRM")) {
      if (clearPersistentLogs()) Serial.println("Persistent log files cleared.");
      else Serial.println("Could not clear persistent logs; is LittleFS mounted?");
      return;
    }
    if (prompt.equalsIgnoreCase("/formatfs CONFIRM")) {
      Serial.println("Formatting the LittleFS data partition. Existing files there will be erased.");
      if (formatMemoryFilesystem()) {
        Serial.println("LittleFS formatted and mounted. Persistent memory is ready.");
      } else {
        Serial.println("Formatting/mounting failed. Check the selected partition scheme and board settings.");
      }
      return;
    }
    if (prompt.equalsIgnoreCase("/help")) {
      Serial.println("Type normal questions or hardware commands for Paroclaw.");
      Serial.println("RGB: turn it blue; blink purple 4 times; turn off for 2 seconds then set red.");
      Serial.println("GPIO: set GPIO 5 high; configure GPIO 4 as input; read GPIO 4.");
      Serial.println("ADC: read analog input on GPIO 4. PWM: set GPIO 6 to 50% duty at 1 kHz.");
      Serial.println("Memory: /logs, /find <word>, /memstats. Persistent log format is compatible with v0.1.1.");
      Serial.println("/clear only clears RAM chat context; persistent logs remain.");
      Serial.println("Destructive: /clearlogs CONFIRM deletes logs; /formatfs CONFIRM formats the entire LittleFS partition.");
      Serial.println("Allowlisted GPIOs: " + allowedPinsText());
      Serial.println("ADC1 pins: " + allowedAdcPinsText());
      return;
    }

    if (WiFi.status() != WL_CONNECTED) {
      Serial.println("Wi-Fi is disconnected. Local memory commands work, but Gemma requests need Wi-Fi and Ollama.");
      logEvent("offline_prompt", prompt);
      return;
    }

    Serial.println("\nYou: " + prompt);
    logEvent("user_prompt", prompt);
    askGemma(prompt);
    Serial.println("\nReady for next prompt.");
  }
}


}  // namespace

// ---------- Public Arduino library API ----------
Paroclaw::Paroclaw() : begun_(false), wifiConnected_(false) {}

bool Paroclaw::begin(const ParoclawConfig& config) {
  if (begun_) {
    Serial.println("[PAROCLAW] begin() was already called; keeping the existing instance.");
    return wifiConnected_;
  }

  Serial.begin(115200);
  delay(1000);
  Serial.setTimeout(30000);

  if (config.wifiSsid == nullptr || config.wifiPassword == nullptr ||
      config.ollamaUrl == nullptr || config.modelName == nullptr ||
      strlen(config.wifiSsid) == 0 || strlen(config.ollamaUrl) == 0 ||
      strlen(config.modelName) == 0) {
    Serial.println("[PAROCLAW] Invalid configuration. Provide Wi-Fi SSID/password, Ollama URL and model name.");
    return false;
  }

  WIFI_SSID = config.wifiSsid;
  WIFI_PASSWORD = config.wifiPassword;
  OLLAMA_URL = config.ollamaUrl;
  MODEL_NAME = config.modelName;
  begun_ = true;
  wifiConnected_ = initializeParoclawAgent();
  return wifiConnected_;
}

void Paroclaw::loop() {
  if (!begun_) return;
  processParoclawLoop();
}

bool Paroclaw::isStarted() const {
  return begun_;
}

bool Paroclaw::isWiFiConnected() const {
  return begun_ && WiFi.status() == WL_CONNECTED;
}

const char* Paroclaw::version() {
  return "0.2.1";
}
