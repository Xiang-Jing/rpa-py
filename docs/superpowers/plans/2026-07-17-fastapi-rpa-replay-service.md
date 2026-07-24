# FastAPI RPA Replay Service Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a FastAPI service that accepts isolated per-request RPA parameters, persists asynchronous jobs, and executes one desktop replay at a time through a FIFO queue.

**Architecture:** A sibling `rpa_api` package owns configuration, path validation, SQLite persistence, scheduling, and child-process execution. FastAPI requests only validate and enqueue; a single scheduler thread claims jobs and starts `rpa_api.runner`, which loads the original script and calls `run()` or `run_once(**row)` without modifying the replay package.

**Tech Stack:** Python 3.10+, FastAPI, Uvicorn, Pydantic v2, SQLite, stdlib `unittest`, subprocesses on Windows.

## Global Constraints

- All new or modified text files must be UTF-8 without BOM.
- Do not modify any generated replay package or its `params.json`.
- Request parameters are job-local and must never be stored in command-line arguments, environment variables, shared globals, or the source package.
- A single scheduler thread runs at most one replay process at a time; requests may enqueue concurrently.
- Script execution is limited to the configured non-empty `allowed_script_roots` list.
- The service listens on `0.0.0.0` by default and has no authentication in this version; documentation must require trusted-network and firewall restrictions.
- Automated tests must not start Wind or perform real desktop input.
- Per user instruction, do not create git commits automatically. Each task ends with a review checkpoint only.

## File Map

- `rpa_api/config.py`: load and validate JSON configuration, resolve project-relative paths.
- `rpa_api/errors.py`: stable API/domain error type and error codes.
- `rpa_api/models.py`: parameter normalization, job statuses, job and execution result types.
- `rpa_api/path_resolver.py`: resolve session IDs/directories/files and AST-check entrypoints.
- `rpa_api/repository.py`: SQLite schema, atomic queue operations, state transitions, recovery.
- `rpa_api/runner.py`: child-process entrypoint that imports one script and invokes its contract.
- `rpa_api/executor.py`: process creation, stdin parameter transfer, logs, cancel, timeout, process-tree termination.
- `rpa_api/scheduler.py`: one FIFO worker and terminal-state mapping.
- `rpa_api/app.py`: FastAPI factory and HTTP endpoints.
- `rpa_api/__main__.py`: `.venv` service startup entrypoint.
- `config/rpa_api.json`: restart-applied service settings.
- `tests/api/`: stdlib unit and integration tests using temporary scripts and databases.

---

### Task 1: Configuration, request normalization, and safe script resolution

**Files:**
- Create: `rpa_api/__init__.py`
- Create: `rpa_api/config.py`
- Create: `rpa_api/errors.py`
- Create: `rpa_api/models.py`
- Create: `rpa_api/path_resolver.py`
- Create: `tests/api/__init__.py`
- Create: `tests/api/test_config_and_paths.py`

**Interfaces:**
- Produces: `ApiConfig.load(path: Path) -> ApiConfig`
- Produces: `normalize_params(value: object, max_rows: int) -> list[dict[str, object]] | None`
- Produces: `resolve_script(value: str, config: ApiConfig) -> ScriptContract`
- Produces: `validate_script_request(contract: ScriptContract, params_rows: list[dict] | None) -> None`

- [ ] **Step 1: Write failing configuration and path tests**

Create tests that construct all files under `tempfile.TemporaryDirectory()` and cover the four accepted path forms, traversal, an outside root, a directory without `run.py`, AST syntax errors, parameter normalization, and entrypoint contracts. The core test API must read as follows:

```python
class PathResolverTests(unittest.TestCase):
    def test_bare_session_id_resolves_under_default_root(self):
        script = self.generated / "20260717_100005" / "run.py"
        write_script(script, "def run():\n    return None\n")
        contract = resolve_script("20260717_100005", self.config)
        self.assertEqual(script.resolve(), contract.path)
        self.assertTrue(contract.has_run)

    def test_parameterized_package_requires_request_params(self):
        script = self.generated / "job" / "run.py"
        write_script(script, "def run_once(value=None):\n    return value\n")
        script.with_name("params.json").write_text("[{}]", encoding="utf-8")
        contract = resolve_script(str(script.parent), self.config)
        with self.assertRaisesRegex(ApiError, "PARAMS_REQUIRED"):
            validate_script_request(contract, None)

    def test_params_are_rejected_when_run_once_is_missing(self):
        script = self.generated / "plain" / "run.py"
        write_script(script, "def run():\n    return None\n")
        contract = resolve_script(str(script), self.config)
        with self.assertRaisesRegex(ApiError, "PARAMS_NOT_SUPPORTED"):
            validate_script_request(contract, [{"value": 1}])

    def test_outside_allowed_root_is_rejected(self):
        script = self.root / "outside" / "run.py"
        write_script(script, "def run():\n    return None\n")
        with self.assertRaisesRegex(ApiError, "SCRIPT_OUTSIDE_ALLOWED_ROOTS"):
            resolve_script(str(script), self.config)
```

- [ ] **Step 2: Run tests and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_config_and_paths -v
```

Expected: import failure for the missing `rpa_api.config`, proving the new boundary does not already exist.

- [ ] **Step 3: Implement the minimal domain types and error contract**

Use these exact public types:

```python
class ApiError(Exception):
    def __init__(self, code: str, message: str, status_code: int, details: dict | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class ScriptContract:
    path: Path
    has_run: bool
    has_run_once: bool
    has_params_file: bool
```

`normalize_params` returns `None` for omitted/null input, wraps one dictionary in a list, copies a list of dictionaries, rejects empty arrays/non-dictionary rows with `INVALID_PARAMS`, and rejects rows beyond `max_rows`.

- [ ] **Step 4: Implement configuration and path algorithms**

`ApiConfig.load` must parse with `json.loads`, resolve relative paths against `project_root`, require existing allowed-root directories, and verify the default root is contained in one allowed root. Path containment must use resolved `Path` values and `candidate.is_relative_to(root)`.

`resolve_script` must use this decision order:

```python
raw = value.strip()
input_path = Path(raw)
is_bare_id = len(input_path.parts) == 1 and input_path.suffix.lower() != ".py"
candidate = config.default_generated_root / input_path if is_bare_id else input_path
if not candidate.is_absolute():
    candidate = config.project_root / candidate
if candidate.is_dir():
    candidate = candidate / "run.py"
path = candidate.resolve(strict=True)
```

After extension/root checks, parse `path.read_text(encoding="utf-8")` with `ast.parse` and inspect only top-level `FunctionDef`/`AsyncFunctionDef` names. Do not import the file.

- [ ] **Step 5: Run focused tests and verify GREEN**

Run the Step 2 command. Expected: all path/config tests pass with no warnings.

- [ ] **Step 6: Review checkpoint**

Run `git diff --check` and confirm no generated file changed. Do not commit.

---

### Task 2: SQLite job repository and atomic FIFO state transitions

**Files:**
- Create: `rpa_api/repository.py`
- Create: `tests/api/test_repository.py`

**Interfaces:**
- Consumes: `JobStatus`, normalized parameter rows.
- Produces: `ReplayJob` dataclass.
- Produces: `JobRepository.initialize()`, job creation/query/list operations, `claim_next()`, `request_cancel()`, `finish_job()`, `recover_interrupted()`, and `healthcheck()`.

Use these exact mutation signatures:

- `create_job(self, *, job_id: str, script_path: Path, params_rows: list[dict] | None, log_path: Path, control_path: Path, max_queue_size: int) -> ReplayJob`
- `claim_next(self) -> ReplayJob | None`
- `request_cancel(self, job_id: str) -> ReplayJob`
- `finish_job(self, job_id: str, status: JobStatus, *, exit_code: int | None, error_code: str | None = None, error_message: str | None = None) -> ReplayJob`
- `recover_interrupted(self) -> int`

- [ ] **Step 1: Write failing repository tests**

Tests must assert queue capacity and creation happen in one transaction, FIFO is based on an integer auto-increment sequence, cancellation never claims a queued job, terminal transitions clear `params_json`, queue position is dynamic, and recovery maps all nonterminal rows to `interrupted/SERVICE_RESTARTED`.

```python
def test_claim_next_is_fifo_and_single_running(self):
    first = self.repo.create_job(self.job_input("first"))
    second = self.repo.create_job(self.job_input("second"))
    claimed = self.repo.claim_next()
    self.assertEqual(first.id, claimed.id)
    self.assertIsNone(self.repo.claim_next())
    self.repo.finish_job(first.id, JobStatus.SUCCEEDED, exit_code=0)
    self.assertEqual(second.id, self.repo.claim_next().id)


def test_finish_clears_stored_params(self):
    job = self.repo.create_job(self.job_input("job", params_rows=[{"secret": "value"}]))
    self.repo.claim_next()
    self.repo.finish_job(job.id, JobStatus.SUCCEEDED, exit_code=0)
    row = self.repo.raw_row(job.id)
    self.assertIsNone(row["params_json"])
```

- [ ] **Step 2: Run repository tests and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_repository -v
```

Expected: import failure for `rpa_api.repository`.

- [ ] **Step 3: Implement schema and connection policy**

Create `replay_jobs` with `sequence INTEGER PRIMARY KEY AUTOINCREMENT`, UUID v4 `id TEXT UNIQUE NOT NULL`, constrained status, script/parameter/time/result paths, and error fields. Every connection must set:

```sql
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;
```

Serialize parameters with `json.dumps(rows, ensure_ascii=False)` and timestamps as timezone-aware UTC ISO strings.

- [ ] **Step 4: Implement atomic state methods**

`create_job` and `claim_next` must use `BEGIN IMMEDIATE`. `claim_next` must first return `None` if any row is `running` or `cancelling`; otherwise select the earliest queued sequence and update it to running in the same transaction. `finish_job` accepts only terminal states and executes:

```sql
UPDATE replay_jobs
SET status = ?, finished_at = ?, exit_code = ?, error_code = ?,
    error_message = ?, params_json = NULL
WHERE id = ? AND status IN ('running', 'cancelling')
```

If the affected-row count is not one, raise a repository state error instead of silently overwriting a concurrent transition.

- [ ] **Step 5: Run repository tests and verify GREEN**

Run the Step 2 command. Expected: all repository tests pass.

- [ ] **Step 6: Review checkpoint**

Inspect the SQLite schema and transaction boundaries; run `git diff --check`. Do not commit.

---

### Task 3: Isolated runner and cancellable subprocess executor

**Files:**
- Create: `rpa_api/runner.py`
- Create: `rpa_api/executor.py`
- Create: `tests/api/test_runner_and_executor.py`

**Interfaces:**
- Consumes: one `ReplayJob`, job-specific log/control paths, `sys.executable`.
- Produces: `runner.main(argv: list[str] | None = None) -> int`.
- Produces: `ProcessExecutor.execute(job, stop_reason: Callable[[], str | None]) -> ExecutionResult`.
- Produces: `ExecutionResult(exit_code: int, stop_reason: str | None, forced: bool)`.

- [ ] **Step 1: Write failing runner tests**

Use temporary scripts that write received values to a separate test output file. Cover no-parameter `run()`, ordered `run_once` rows, signature mismatch with the exact one-based row number, script exceptions, and proof that a source `params.json` remains byte-for-byte unchanged.

```python
def test_runner_calls_run_once_for_each_request_row_without_touching_params_file(self):
    original = b'[{"value":"original"}]'
    self.params_file.write_bytes(original)
    result = run_runner(self.script, [{"value": "a"}, {"value": "b"}])
    self.assertEqual(0, result.returncode, result.stderr)
    self.assertEqual(["a", "b"], json.loads(self.output.read_text(encoding="utf-8")))
    self.assertEqual(original, self.params_file.read_bytes())
```

- [ ] **Step 2: Run runner tests and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_runner_and_executor -v
```

Expected: import failure for the missing runner/executor.

- [ ] **Step 3: Implement the runner**

The scheduler passes stdin JSON shaped as `{"params": null}` or `{"params": [{"value": "example"}]}`. Load the target with a unique module name:

```python
spec = importlib.util.spec_from_file_location(f"rpa_replay_{uuid.uuid4().hex}", script_path)
if spec is None or spec.loader is None:
    raise RuntimeError(f"无法加载脚本: {script_path}")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
```

For every parameter row, call `inspect.signature(module.run_once).bind(**row)` before invocation. Print only row indexes and tracebacks, never the row dictionary. Return 0 on success, 130 on `KeyboardInterrupt`, and 1 on other exceptions.

- [ ] **Step 4: Write and run executor cancel/timeout tests**

Add tests for normal exit, control-aware cancellation, a script that ignores control and requires forced termination, and timeout. Verify each test process has its own log and control file. Run the Step 2 command and expect executor-specific failures before implementation.

- [ ] **Step 5: Implement process execution**

Create the child with project-root cwd, `RPA_CONTROL_FILE`, UTF-8 environment settings, merged stdout/stderr log, piped stdin, and a new process group. Write the JSON payload to stdin and close it immediately.

Polling rules:

```python
while process.poll() is None:
    reason = stop_reason()
    if reason is None and elapsed >= config.job_timeout_seconds:
        reason = "timeout"
    if reason is not None and stop_started_at is None:
        write_control_atomic(control_path, stop=True)
        stop_started_at = time.monotonic()
        final_reason = reason
    if stop_started_at is not None and time.monotonic() - stop_started_at >= config.cancel_grace_seconds:
        terminate_process_tree(process)
        forced = True
    time.sleep(0.1)
```

On Windows, terminate only the recorded PID tree with `taskkill /PID <pid> /T /F`; on non-Windows test environments use a new session and `os.killpg`. Never terminate by executable name.

- [ ] **Step 6: Run executor tests and verify GREEN**

Run the Step 2 command. Expected: all runner/executor tests pass and no source `params.json` changes.

- [ ] **Step 7: Review checkpoint**

Inspect child arguments and environment to confirm parameters appear only on stdin. Do not commit.

---

### Task 4: Single-worker scheduler and restart recovery

**Files:**
- Create: `rpa_api/scheduler.py`
- Create: `tests/api/test_scheduler.py`

**Interfaces:**
- Consumes: `JobRepository`, `ProcessExecutor`, `resolve_script`, and stored job data.
- Produces: `ReplayScheduler.start()`, `stop()`, `is_alive()`, and `notify()`.

- [ ] **Step 1: Write failing scheduler tests**

Use a fake executor that records job IDs and blocks on events. Submit simultaneous jobs and prove strict FIFO plus maximum concurrency of one. Cover pre-execution path revalidation, success, script failure, user cancel, timeout, graceful service shutdown, and continuation to the next queued job.

```python
def test_scheduler_runs_fifo_with_maximum_concurrency_one(self):
    jobs = [self.create_job(str(i)) for i in range(3)]
    self.scheduler.start()
    self.executor.release_all()
    self.wait_for_terminal(jobs)
    self.assertEqual([job.id for job in jobs], self.executor.started_ids)
    self.assertEqual(1, self.executor.max_concurrency)
```

- [ ] **Step 2: Run scheduler tests and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_scheduler -v
```

Expected: import failure for `rpa_api.scheduler`.

- [ ] **Step 3: Implement scheduler lifecycle**

At startup call `repository.recover_interrupted()` before starting the daemon thread. The loop waits on a condition/event when the queue is empty and calls `claim_next()` after every notification. Before execution, re-resolve the stored absolute path and repeat contract validation using stored rows.

Map results exactly:

- exit 0 with no stop reason: `succeeded`.
- nonzero with no stop reason: `failed/SCRIPT_FAILED`.
- `cancel`: `cancelled` regardless of child exit code.
- `timeout`: `failed/JOB_TIMEOUT`.
- `shutdown`: `interrupted/SERVICE_STOPPED`.
- path or contract revalidation failure: `failed` with the original domain error code.

Catch all scheduler-loop exceptions, fail only the claimed job when possible, keep the loop alive, and expose a false health state only if the worker thread itself exits.

- [ ] **Step 4: Run scheduler tests and verify GREEN**

Run the Step 2 command. Expected: all scheduler tests pass without hanging child processes.

- [ ] **Step 5: Review checkpoint**

Verify shutdown joins the thread with a bounded timeout and no second worker can be started. Do not commit.

---

### Task 5: FastAPI endpoints, error responses, logs, and health

**Files:**
- Create: `rpa_api/app.py`
- Create: `tests/api/test_app.py`

**Interfaces:**
- Consumes: configuration, resolver, repository, scheduler.
- Produces: `create_app(config: ApiConfig) -> FastAPI`.
- Produces endpoints from design sections 6.1 through 6.6.

- [ ] **Step 1: Write failing API tests**

Use `fastapi.testclient.TestClient` with a temporary config/data directory. Cover HTTP 202 creation, one-object normalization, query/list pagination, byte-offset logs containing Chinese text, queued/running cancellation, queue full, unified errors, no parameter echo, and health 503 when the worker is not alive.

```python
def test_create_parameterized_replay_returns_202_without_echoing_params(self):
    response = self.client.post("/api/v1/replays", json={
        "script": str(self.script_dir),
        "params": {"stock_code": "688825.SH"},
    })
    self.assertEqual(202, response.status_code)
    body = response.json()
    self.assertEqual("queued", body["status"])
    self.assertNotIn("params", json.dumps(body, ensure_ascii=False))


def test_domain_error_has_stable_shape(self):
    response = self.client.post("/api/v1/replays", json={"script": "missing"})
    self.assertEqual(404, response.status_code)
    self.assertEqual("SCRIPT_NOT_FOUND", response.json()["error"]["code"])
```

- [ ] **Step 2: Run API tests and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_app -v
```

Expected: import failure for `rpa_api.app`.

- [ ] **Step 3: Implement app factory and lifespan**

`create_app` constructs the repository, executor, and scheduler once. Its async lifespan initializes/recover-starts on entry and requests bounded scheduler shutdown on exit. Register an `ApiError` exception handler returning:

```python
JSONResponse(
    status_code=exc.status_code,
    content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
)
```

Unexpected request validation uses `INVALID_REQUEST`; unexpected server exceptions are logged and return `INTERNAL_ERROR` without a traceback in the response.

- [ ] **Step 4: Implement endpoints and UTF-8-safe log paging**

Creation resolves/validates before creating UUID-specific job paths, persists through the repository, calls `scheduler.notify()`, and returns 202. Cancellation updates repository state before notifying the scheduler.

For log paging, read at most `limit + 3` bytes and choose the shortest prefix between `limit` and `limit + 3` bytes that decodes as UTF-8 without splitting a character (or all remaining bytes at EOF), then return:

```json
{
  "text": "日志内容",
  "next_offset": 12,
  "eof": false
}
```

Reject negative offsets and limits outside 1..1048576.

- [ ] **Step 5: Run API tests and verify GREEN**

Run the Step 2 command. Expected: all endpoint tests pass with stable JSON error shapes.

- [ ] **Step 6: Review checkpoint**

Confirm no response model includes `params_json`, `control_path`, or other internal values. Do not commit.

---

### Task 6: Startup, default configuration, dependencies, documentation, and full verification

**Files:**
- Create: `rpa_api/__main__.py`
- Create: `config/rpa_api.json`
- Modify: `requirements.txt`
- Modify: `.gitignore`
- Modify: `README.md`
- Test: `tests/api/test_startup.py`

**Interfaces:**
- Consumes: `load_config()` and `create_app()`.
- Produces: `.\.venv\Scripts\python.exe -m rpa_api` startup command.

- [ ] **Step 1: Write failing startup/config test**

Test that the committed JSON config loads, defaults to `0.0.0.0:8000`, has a list of allowed roots, places runtime data outside generated packages, and that importing `rpa_api.__main__` does not start a server.

- [ ] **Step 2: Run startup test and verify RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_startup -v
```

Expected: missing startup module or config file.

- [ ] **Step 3: Add deployment files**

`rpa_api.__main__.main()` loads `config/rpa_api.json`, creates the app, and calls:

```python
uvicorn.run(app, host=config.host, port=config.port)
```

Add these verified Python 3.10-compatible dependency ranges to `requirements.txt`:

```text
fastapi>=0.139,<0.140
uvicorn>=0.51,<0.52
```

Add `/var/` to `.gitignore`. Write the approved config exactly as specified in the design.

- [ ] **Step 4: Document usage and examples**

README must include dependency installation, `.venv` startup, LAN/firewall warning, configuration-restart behavior, all accepted script path forms, parameterized and no-parameter curl/PowerShell examples, status/log/cancel calls, status meanings, and the guarantee that source `params.json` is never modified.

- [ ] **Step 5: Run focused startup test and verify GREEN**

Run the Step 2 command. Expected: all startup tests pass.

- [ ] **Step 6: Install dependencies into the existing virtual environment**

Run:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Expected: FastAPI and Uvicorn import successfully from `D:\git\rpa-py\.venv`.

- [ ] **Step 7: Run all API tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/api -v
```

Expected: all tests pass, no processes remain, and no real desktop actions occur.

- [ ] **Step 8: Run all existing regression smoke tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m tests.smoke_model
.\.venv\Scripts\python.exe -m tests.smoke_worker
.\.venv\Scripts\python.exe -m tests.smoke_runtime
.\.venv\Scripts\python.exe -m tests.smoke_generate
.\.venv\Scripts\python.exe -m tests.smoke_hotkey
.\.venv\Scripts\python.exe -m tests.smoke_image_ocr
```

Expected: every existing smoke suite reports success.

- [ ] **Step 9: Compile and encoding verification**

Run:

```powershell
.\.venv\Scripts\python.exe -m compileall rpa_api tests/api
git diff --check
```

Then use a byte-level check to assert that every added/modified text file does not begin with `EF BB BF`. Expected: compilation succeeds, no whitespace errors, and zero BOM-bearing files.

- [ ] **Step 10: Local HTTP smoke test without desktop replay**

Start the service with the project `.venv`, call `/health`, submit a temporary no-op fixture script located under a temporary configured allowed root, poll it to `succeeded`, and stop the service. Do not invoke a generated Wind replay.

- [ ] **Step 11: Final review checkpoint**

Inspect `git status --short` and provide the user with changed-file summary, test evidence, startup command, endpoint examples, and any residual risks. Do not commit.
