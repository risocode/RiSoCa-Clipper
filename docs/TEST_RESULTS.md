# Local Test Results

## Final verification

The following checks were run from PowerShell with `.env` loading explicitly disabled:

```powershell
$env:PYTHON_DOTENV_DISABLED = '1'
.\.venv\Scripts\python.exe -m compileall -q shorts_generator tests main.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
git diff --check
```

**Results:** Python compilation passed; `unittest` passed **72 tests in 0.661 seconds**; `git diff --check` passed.

## Coverage added or extended

- Content classifier samples the beginning, middle, and end of a long transcript and maps unsupported labels to safe defaults.
- Research cache changes when provider/model changes.
- Ollama retries one completed empty response and reports a clear error after a second empty answer.
- Faster-Whisper auto mode selects CUDA from CTranslate2 capability and falls back to CPU when no CUDA device is visible.
- Reused source downloads respect the requested maximum resolution.
- Existing clip rerenders use current framing/caption settings while keeping unrelated job options.
- Vision crop prompts specify source/frame constraints, and non-finite boxes/importance are rejected.
- Provider error bodies and raw/signed URLs do not appear in tested diagnostics.

## Other tooling

- The repository uses `unittest`; `ruff`, `mypy`, ESLint, and a frontend build configuration are not present.
- `pytest` was attempted. The executable installed outside the project environment could not import the local package at first; after setting `PYTHONPATH`, it still lacked the project `requests` dependency. `pytest` is not installed in `.venv`, so no pytest result is claimed. The project-native `unittest` suite runs and passes in `.venv`.
- No type-checker or linter was added as a new dependency in this pass.
- No live RunPod, Ollama, MuAPI, Gemini, OpenAI, Cloudflare, or R2 request was made. Such integration and performance checks require a separate authorized runtime test.

Do not count an unavailable pytest/lint/type-check as passed.
