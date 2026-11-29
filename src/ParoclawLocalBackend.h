/*
 * Paroclaw - ESP32-S3 local AI agent library
 * Copyright (C) 2026 Dhruv Kotian
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Optional adapter from ParoClaw to the ESP32-S3 LLM Runtime.
 *
 * This header uses only llm::Backend from <LlmBackend.h>. It does not include
 * LlmRuntime.h, LlmService.h or any engine header, so the adapter works with
 * the local worker, a remote backend or a test double.
 *
 * The include is guarded: a ParoClaw build without the runtime library still
 * compiles, and PAROCLAW_HAS_LOCAL_LLM is left undefined.
 */
#ifndef PAROCLAW_LOCAL_BACKEND_H
#define PAROCLAW_LOCAL_BACKEND_H

#include <Arduino.h>

#if defined(__has_include)
#if __has_include(<LlmBackend.h>)
#include <LlmBackend.h>
#define PAROCLAW_HAS_LOCAL_LLM 1
#endif
#endif

#ifdef PAROCLAW_HAS_LOCAL_LLM

/**
 * Collects one request's text. onToken() and onDone() are called by the
 * backend, which for the local worker means the worker task. The sink must
 * outlive the request; complete() below guarantees that.
 */
class ParoclawCollectingSink : public llm::TokenSink {
 public:
  explicit ParoclawCollectingSink(String &out) : out_(out) {}

  bool onToken(int, const char *piece) override {
    out_ += piece;
    return true;
  }

  void onDone(llm::Result result, int tokens) override {
    result_ = result;
    tokens_ = tokens;
    done_ = true;
  }

  bool done() const { return done_; }
  llm::Result result() const { return result_; }
  int tokens() const { return tokens_; }

 private:
  String &out_;
  llm::Result result_ = llm::Result::kError;
  int tokens_ = 0;
  bool done_ = false;
};

/**
 * Blocking convenience over an llm::Backend.
 *
 * ParoClaw owns the prompt format, the tool schema and the conversation
 * history. This adapter only submits a prompt and returns the generated text,
 * so the runtime never learns a ParoClaw type and ParoClaw never learns a
 * transformer type.
 *
 * The backend is borrowed. The application constructs it (normally
 * LlmService) and keeps it alive for the adapter's lifetime.
 */
class ParoclawLocalBackend {
 public:
  explicit ParoclawLocalBackend(llm::Backend &backend) : backend_(backend) {}

  bool begin() { return backend_.begin(); }

  llm::Capabilities capabilities() const { return backend_.capabilities(); }

  /**
   * Submit one prompt and block until it finishes.
   *
   * Returns true only on llm::Result::kOk. On a wait timeout the request is
   * cancelled and the call still waits for the terminal result before it
   * returns, so the stack sink is never left behind. `out` is cleared first.
   */
  bool complete(const char *prompt, int maxTokens, String &out,
                uint32_t timeoutMs = 0) {
    out = "";
    last_ = llm::Result::kError;
    if (prompt == nullptr || maxTokens <= 0) {
      return false;
    }

    ParoclawCollectingSink sink(out);
    llm::Request request;
    request.prompt = prompt;
    request.maxTokens = maxTokens;
    request.timeoutMs = timeoutMs;

    const uint32_t id = backend_.submit(request, &sink);
    if (id == 0) {
      return false;
    }

    // Give the request's own timeout room to fire first, then cancel if the
    // wait budget still expires.
    uint32_t waitBudget = 0;
    if (timeoutMs != 0) {
      waitBudget = timeoutMs > 0xFFFFFFFFu - 1000u ? 0 : timeoutMs + 1000u;
    }
    last_ = backend_.wait(id, waitBudget);
    if (last_ == llm::Result::kBusy) {
      backend_.cancel(id);
      last_ = backend_.wait(id, 0);
    }
    return last_ == llm::Result::kOk;
  }

  llm::Result lastResult() const { return last_; }

  const char *lastResultName() const { return name(last_); }

  static const char *name(llm::Result result) {
    switch (result) {
      case llm::Result::kOk: return "ok";
      case llm::Result::kCancelled: return "cancelled";
      case llm::Result::kTimeout: return "timeout";
      case llm::Result::kBusy: return "busy";
      case llm::Result::kError: return "error";
    }
    return "?";
  }

 private:
  llm::Backend &backend_;
  llm::Result last_ = llm::Result::kError;
};

#endif  // PAROCLAW_HAS_LOCAL_LLM

#endif  // PAROCLAW_LOCAL_BACKEND_H
