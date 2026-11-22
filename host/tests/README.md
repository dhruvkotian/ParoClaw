# Host offline tests

These tests use only the Python standard library and temporary SQLite files; they do not touch the real device, the eye, or Ollama. Camera calls are served by a local mock HTTP server.

```sh
cd host/tests
python3 test_world_camera.py   # self-model, observations, ingest, camera client, image messages
python3 test_turn_camera.py    # full turn: camera_snapshot -> image message -> world scene
python3 test_reflect.py        # policy rejection -> lesson -> next system prompt
```

Each script prints `PASS`/`FAIL` lines and exits non-zero on failure.
