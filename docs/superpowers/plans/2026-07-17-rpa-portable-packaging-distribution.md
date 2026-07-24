# RPA Portable Packaging and Distribution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use **superpowers:subagent-driven-development** (recommended) or **superpowers:executing-plans** to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Build Windows x64 portable Engine and Full ZIP artifacts that run without Python or the source project, while keeping configuration, flows, generated recordings, job data, and logs external to the executable directory.

**Architecture:** Package RpaEngine.exe and RpaApi.exe as PyInstaller onedir executables sharing one app\_internal dependency tree. RpaEngine.exe owns recording, generation, manual replay, and isolated run-job execution; RpaApi.exe owns HTTP, the single-worker queue, persistence, retention, and local lifecycle control. All mutable paths resolve from the portable root, and source-mode execution through the existing venv remains supported.

**Tech Stack:** Python 3.12, PyInstaller 6.x, FastAPI 0.139.x, Uvicorn 0.51.x, SQLite WAL, Tkinter, pywin32, pywinauto, uiautomation, OpenCV, standard-library logging, Windows CMD and PowerShell.

## Global Constraints

- Work on branch **feature/addrpapackage** and preserve unrelated untracked **HANDOFF.md**.
- Use the existing **.venv** for development, tests, and builds.
- Target Windows 10/11 x64; target machines do not require Python, source code, venv, administrator rights, or an installer.
- Produce a shared onedir layout with **RpaApi.exe**, **RpaEngine.exe**, and **app\_internal**; do not use onefile mode.
- Double-clicking RpaEngine.exe opens the existing toolbar without a persistent console window.
- RpaApi.exe executes jobs through RpaEngine.exe, never through frozen **sys.executable -m rpa_api.runner**.
- Store new recordings in **generated** and API-published flows in **flows**; publishing remains a manual whole-directory copy.
- API defaults to **flows** and only executes resolved scripts under the configured **allowed_script_roots** list.
- Request params apply only to one job and never write or replace a flow package's params.json.
- Keep params inside the private SQLite task row through the 15-day task-retention window; never expose them in public API responses, job.json, replay headers, or service logs.
- Execute at most one desktop replay at a time; one replay-creation POST equals one job.
- Use readable job directories shaped as **jobs\YYYY-MM-DD\HH-MM-SS__flow-name__shortuuid**.
- Rotate API and Engine logs by local calendar date and retain terminal jobs/logs for exactly 15 days by default.
- Stopping the API interrupts the running job, preserves queued jobs, and lets queued jobs continue after restart.
- Do not add authentication, a remote shutdown endpoint, automatic flow publication, automatic update, Windows Service setup, scheduled tasks, or firewall changes.
- All new or modified text files must be UTF-8 without BOM.
- The plan includes review checkpoints only. Do not commit unless the user gives explicit commit authorization.

**Approved design:** docs/superpowers/specs/2026-07-17-rpa-portable-packaging-distribution-design.md

**Current baseline:** Run on 2026-07-17 with **.\.venv\Scripts\python.exe -m unittest discover -s tests/api -v**: 51 tests passed.

---

## File map

### New focused modules

- **rpa/portable.py** — detect source/frozen portable root, resolve portable paths, and materialize missing configs from examples.
- **rpa/engine_config.py** — parse RpaEngine settings without importing the GUI.
- **rpa/engine_main.py** — RpaEngine executable entry point and self-command builder.
- **rpa/engine_runner.py** — isolated run.py loader and one-job execution contract.
- **rpa/logging_utils.py** — date-named UTF-8 log handler and dated-log cleanup.
- **rpa_api/job_files.py** — safe human-readable job paths, job.json, and replay-log headers.
- **rpa_api/maintenance.py** — daily terminal-job and API-log retention worker.
- **rpa_api/instance.py** — local API singleton, process identity, shutdown request, status, and stale-instance handling.
- **packaging/rpa_engine.spec** — Engine-only PyInstaller build.
- **packaging/rpa_full.spec** — shared-dependency Engine plus API PyInstaller build.
- **packaging/verify_package.ps1** — packaged artifact structural and no-Python smoke verification.
- **build.ps1** — versioned Engine/Full release orchestration.
- **docs/PACKAGING.md** — maintainer and deployment instructions.

### Existing modules changed

- **rpa/config.py**, **rpa/cli.py**, **rpa/ui/toolbar.py**, **rpa/recorder/session.py** — use EngineConfig paths and frozen self-spawning.
- **rpa_api/config.py**, **rpa_api/executor.py**, **rpa_api/app.py**, **rpa_api/repository.py**, **rpa_api/scheduler.py**, **rpa_api/__main__.py** — portable paths, Engine executable invocation, readable task files, retention, queued recovery, and local lifecycle modes.
- **rpa_api/runner.py** — retain a thin source-compatibility wrapper around rpa.engine_runner.
- **config/**, **requirements.txt**, **requirements-build.txt**, **.gitignore**, **README.md**, **VERSION** — examples, dependencies, build metadata, ignores, and user documentation.

---

### Task 1: Portable-root detection and split configuration

**Files:**
- Create: **rpa/portable.py**
- Create: **rpa/engine_config.py**
- Create: **config/rpa_engine.example.json**
- Create: **config/rpa_engine.json**
- Create: **config/rpa_api.example.json**
- Modify: **rpa/config.py**
- Modify: **rpa_api/config.py**
- Modify: **config/rpa_api.json**
- Create: **tests/test_portable_config.py**
- Modify: **tests/api/test_config_and_paths.py**
- Modify: **tests/api/test_startup.py**

**Interfaces:**
- Produces: **detect_portable_root(frozen=None, executable=None, source_file=None) -> Path**
- Produces: **resolve_portable_path(value: str, root: Path, field: str) -> Path**
- Produces: **materialize_config(config_path: Path, example_path: Path) -> Path**
- Produces: **EngineConfig.load(path=None, portable_root=None) -> EngineConfig**
- Replaces ApiConfig fields **project_root/default_generated_root** with **portable_root/default_script_root**
- Adds ApiConfig fields **engine_executable**, **shutdown_grace_seconds**, **job_retention_days**, and **log_retention_days**

- [ ] **Step 1: Write failing portable-root and EngineConfig tests**

Add exact cases:

~~~python
def test_frozen_root_is_parent_of_app_directory(self):
    executable = self.root / "RpaPortable" / "app" / "RpaEngine.exe"
    self.assertEqual(
        self.root / "RpaPortable",
        detect_portable_root(frozen=True, executable=executable),
    )

def test_source_root_is_parent_of_rpa_package(self):
    source = self.root / "repo" / "rpa" / "portable.py"
    self.assertEqual(
        self.root / "repo",
        detect_portable_root(frozen=False, source_file=source),
    )

def test_missing_config_is_copied_from_example_without_overwriting_existing(self):
    example = self.root / "config" / "rpa_engine.example.json"
    config = self.root / "config" / "rpa_engine.json"
    example.parent.mkdir(parents=True)
    example.write_text('{"generated_dir":"generated"}', encoding="utf-8")
    materialize_config(config, example)
    self.assertEqual(example.read_bytes(), config.read_bytes())
    config.write_text('{"generated_dir":"custom"}', encoding="utf-8")
    materialize_config(config, example)
    self.assertIn("custom", config.read_text(encoding="utf-8"))
~~~

Also assert EngineConfig resolves **generated**, **flows**, and **var/rpa_engine/logs** from the portable root and accepts absolute paths.

- [ ] **Step 2: Update API config tests for the approved field names**

Construct ApiConfig with this exact public shape:

~~~python
ApiConfig(
    portable_root=self.root,
    config_path=self.root / "config" / "rpa_api.json",
    host="127.0.0.1",
    port=8000,
    default_script_root=self.root / "flows",
    allowed_script_roots=(self.root / "flows",),
    engine_executable=self.root / "app" / "RpaEngine.exe",
    data_dir=self.root / "var" / "rpa_api",
    cancel_grace_seconds=0.2,
    shutdown_grace_seconds=2.0,
    job_timeout_seconds=5.0,
    max_queue_size=20,
    max_params_rows=20,
    job_retention_days=15,
    log_retention_days=15,
)
~~~

Tests must prove relative config values resolve from **portable_root**, **default_script_root** lies under one allowed root, **data_dir** lies outside every allowed script root, and missing Engine executable is reported at execution/startup time rather than preventing pure config parsing.

- [ ] **Step 3: Run focused tests and verify RED**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m unittest tests.test_portable_config tests.api.test_config_and_paths tests.api.test_startup -v
~~~

Expected: import failures for rpa.portable/rpa.engine_config and constructor failures for the new ApiConfig fields.

- [ ] **Step 4: Implement portable-root helpers**

Use these algorithms:

~~~python
def detect_portable_root(*, frozen=None, executable=None, source_file=None):
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if frozen:
        exe = Path(sys.executable if executable is None else executable).resolve()
        return exe.parent.parent
    module_file = Path(__file__ if source_file is None else source_file).resolve()
    return module_file.parent.parent

def resolve_portable_path(value, root, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是非空路径字符串")
    candidate = Path(value.strip())
    return (candidate if candidate.is_absolute() else root / candidate).resolve()

def materialize_config(config_path, example_path):
    if config_path.exists():
        return config_path
    config_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = config_path.with_suffix(config_path.suffix + ".tmp")
    temporary.write_bytes(example_path.read_bytes())
    os.replace(temporary, config_path)
    return config_path
~~~

Do not write a BOM. Raise a stable configuration error when neither the formal nor example config exists.

- [ ] **Step 5: Implement EngineConfig and refactor rpa/config.py paths**

EngineConfig fields:

~~~python
@dataclass(frozen=True)
class EngineConfig:
    portable_root: Path
    config_path: Path
    generated_dir: Path
    published_flows_dir: Path
    log_dir: Path
    log_retention_days: int
~~~

Make rpa/config.py retain existing OCR, hotkey, click, and threshold settings, but derive only these path constants from EngineConfig:

~~~python
ROOT = ENGINE_CONFIG.portable_root
GENERATED_DIR = ENGINE_CONFIG.generated_dir
RECORDINGS_DIR = ROOT / "recordings"  # legacy read compatibility
~~~

Create generated, flows, and log directories lazily at first use, not while importing pure modules.

- [ ] **Step 6: Refactor ApiConfig and committed examples**

Use the approved keys exactly:

~~~json
{
  "host": "0.0.0.0",
  "port": 8000,
  "default_script_root": "flows",
  "allowed_script_roots": ["flows"],
  "engine_executable": "app/RpaEngine.exe",
  "data_dir": "var/rpa_api",
  "cancel_grace_seconds": 5,
  "shutdown_grace_seconds": 15,
  "job_timeout_seconds": 3600,
  "max_queue_size": 100,
  "max_params_rows": 1000,
  "job_retention_days": 15,
  "log_retention_days": 15
}
~~~

Keep **config/rpa_api.json** for source development and create byte-equivalent example defaults. Rename resolver uses from **default_generated_root** to **default_script_root**.

- [ ] **Step 7: Run focused tests and verify GREEN**

Run the Step 3 command. Expected: all focused tests pass.

- [ ] **Step 8: Review checkpoint**

Run:

~~~powershell
git diff --check
git status --short
~~~

Confirm HANDOFF.md is untouched and no generated or var content is staged. Do not commit.

---

### Task 2: RpaEngine executable entry point and frozen-safe child execution

**Files:**
- Create: **rpa/engine_main.py**
- Create: **rpa/engine_runner.py**
- Modify: **rpa/cli.py**
- Modify: **rpa/recorder/session.py**
- Modify: **rpa/ui/toolbar.py**
- Modify: **rpa_api/runner.py**
- Create: **tests/test_engine_main.py**
- Modify: **tests/api/test_runner_and_executor.py**

**Interfaces:**
- Produces: **engine_main.main(argv: list[str] | None = None) -> int**
- Produces: **build_self_command(args: Sequence[str], frozen=None, executable=None) -> list[str]**
- Produces: **engine_runner.run_script(script_path: Path, params_rows: list[dict] | None) -> None**
- Produces internal command: **RpaEngine.exe run-job --script PATH --job-dir DIR**
- Preserves source commands through **python -m rpa.engine_main**

- [ ] **Step 1: Write failing Engine entry-point tests**

Cover no-argument GUI dispatch, source/frozen self-command construction, run-job logging, ordered params, signature mismatch, KeyboardInterrupt, and source params.json immutability:

~~~python
def test_no_arguments_open_toolbar(self):
    with patch("rpa.ui.toolbar.main", return_value=0) as toolbar:
        self.assertEqual(0, engine_main.main([]))
    toolbar.assert_called_once_with()

def test_frozen_self_command_reuses_engine_executable(self):
    command = build_self_command(
        ["record", "-g"],
        frozen=True,
        executable=Path(r"D:\RpaPortable\app\RpaEngine.exe"),
    )
    self.assertEqual(
        [r"D:\RpaPortable\app\RpaEngine.exe", "record", "-g"],
        command,
    )

def test_source_self_command_uses_module_entry(self):
    command = build_self_command(["record"], frozen=False, executable=Path(sys.executable))
    self.assertEqual([sys.executable, "-m", "rpa.engine_main", "record"], command)
~~~

- [ ] **Step 2: Run focused tests and verify RED**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m unittest tests.test_engine_main tests.api.test_runner_and_executor -v
~~~

Expected: missing rpa.engine_main/rpa.engine_runner.

- [ ] **Step 3: Move the isolated script contract into rpa.engine_runner**

Move the current unique-module loader and run/run_once logic without importing FastAPI code. Keep this exact contract:

~~~python
def run_script(script_path, params_rows):
    module = _load_module(script_path)
    if params_rows is None:
        entrypoint = getattr(module, "run", None)
        if not callable(entrypoint):
            raise RuntimeError("脚本没有可调用的 run()")
        entrypoint()
        return
    entrypoint = getattr(module, "run_once", None)
    if not callable(entrypoint):
        raise RuntimeError("脚本没有可调用的 run_once()")
    signature = inspect.signature(entrypoint)
    for index, row in enumerate(params_rows, 1):
        signature.bind(**row)
        print(f"=== 执行参数行 {index}/{len(params_rows)} ===", flush=True)
        entrypoint(**row)
~~~

Keep rpa_api/runner.py as a compatibility wrapper that imports and delegates to rpa.engine_runner for source-mode callers until all old entry uses are removed.

- [ ] **Step 4: Implement engine_main argument dispatch**

Use argparse with these modes:

~~~text
RpaEngine.exe                         -> gui
RpaEngine.exe gui                     -> gui
RpaEngine.exe record ...              -> rpa.cli record
RpaEngine.exe generate ...            -> rpa.cli generate
RpaEngine.exe enrich ...              -> rpa.cli enrich
RpaEngine.exe run-job --script P --job-dir D
~~~

run-job must:

1. Resolve script and job directory.
2. Open **job-dir\replay.log** in append mode with UTF-8.
3. Redirect sys.stdout/sys.stderr before reading payload or importing run.py.
4. Read stdin JSON shaped as **{"params": null}** or **{"params": [objects]}**.
5. Return 0, 130 for KeyboardInterrupt, or 1 with traceback.

- [ ] **Step 5: Make toolbar subprocesses reuse RpaEngine.exe when frozen**

Replace both current sys.executable child commands:

~~~python
record_cmd = build_self_command(["record", "-g", "--style", "runtime"])
play_cmd = build_self_command([
    "run-job",
    "--script", str(script),
    "--job-dir", str(manual_job_dir),
])
~~~

For manual toolbar replay, provide stdin **{"params": null}** only for scripts without params.json; preserve the toolbar's existing params-file behavior for parameterized manual playback by loading that file in the toolbar and passing normalized rows through stdin. Keep RPA_CONTROL_FILE and child log capture.

Ensure recorder output uses EngineConfig.generated_dir instead of the process working directory.

- [ ] **Step 6: Run focused tests and verify GREEN**

Run the Step 2 command. Expected: all Engine and runner tests pass, including byte-for-byte params.json preservation.

- [ ] **Step 7: Run recorder/generator regression tests**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m tests.smoke_generate
.\.venv\Scripts\python.exe -m tests.smoke_worker
~~~

Expected: both smoke suites pass and write only to their temporary fixtures.

- [ ] **Step 8: Review checkpoint**

Search for frozen-unsafe child invocation:

~~~powershell
rg -n "sys\.executable.*-m.*rpa|sys\.executable.*run\.py" rpa rpa_api
git diff --check
~~~

Expected: no toolbar/API execution path treats a frozen executable as python.exe. Do not commit.

---

### Task 3: API executor invokes RpaEngine and preserves process isolation

**Files:**
- Modify: **rpa_api/executor.py**
- Modify: **rpa_api/config.py**
- Modify: **tests/api/test_runner_and_executor.py**
- Modify: **tests/api/test_startup.py**

**Interfaces:**
- Produces: **build_engine_command(config: ApiConfig, job: ReplayJob) -> list[str]**
- ProcessExecutor passes **RPA_CONTROL_FILE**, **RPA_JOB_DIR**, and **RPA_ARTIFACTS_DIR**
- Source mode falls back to **python -m rpa.engine_main** only when the configured EXE is absent and sys.frozen is false

- [ ] **Step 1: Write failing command-selection tests**

~~~python
def test_packaged_command_uses_configured_engine_executable(self):
    self.config.engine_executable.write_bytes(b"MZ")
    command = build_engine_command(self.config, self.job)
    self.assertEqual(str(self.config.engine_executable), command[0])
    self.assertEqual("run-job", command[1])
    self.assertNotIn("rpa_api.runner", command)

def test_source_mode_falls_back_to_engine_module(self):
    with patch.object(sys, "frozen", False, create=True):
        command = build_engine_command(self.config, self.job)
    self.assertEqual(
        [sys.executable, "-m", "rpa.engine_main"],
        command[:3],
    )

def test_frozen_mode_rejects_missing_engine(self):
    with patch.object(sys, "frozen", True, create=True):
        with self.assertRaisesRegex(RuntimeError, "RpaEngine.exe"):
            build_engine_command(self.config, self.job)
~~~

- [ ] **Step 2: Run executor tests and verify RED**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_runner_and_executor tests.api.test_startup -v
~~~

Expected: build_engine_command is missing and old tests observe rpa_api.runner.

- [ ] **Step 3: Implement Engine command construction and environment**

Construct:

~~~python
prefix = (
    [str(config.engine_executable)]
    if config.engine_executable.is_file()
    else [sys.executable, "-m", "rpa.engine_main"]
)
return prefix + [
    "run-job",
    "--script", str(job.script_path),
    "--job-dir", str(job.log_path.parent),
]
~~~

Reject the source fallback when frozen. Set:

~~~python
env["RPA_CONTROL_FILE"] = str(job.control_path)
env["RPA_JOB_DIR"] = str(job.log_path.parent)
env["RPA_ARTIFACTS_DIR"] = str(job.log_path.parent / "artifacts")
env["PYTHONUTF8"] = "1"
env["PYTHONIOENCODING"] = "utf-8"
~~~

Open replay.log in append mode so the metadata header is retained. Continue passing params only on stdin. On Windows create a new process group and suppress a child console window for packaged Engine execution.

- [ ] **Step 4: Preserve cancel, timeout, and exact-process-tree semantics**

Keep cooperative control-file stop first, then terminate only the spawned PID tree after cancel_grace_seconds. Do not terminate by executable name. Add a test that two executors use distinct job/control/artifact paths.

- [ ] **Step 5: Run focused tests and verify GREEN**

Run the Step 2 command. Expected: all executor/startup tests pass.

- [ ] **Step 6: Run the complete API baseline**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/api -v
~~~

Expected: all API tests pass; update the recorded count in the execution notes if new tests increase it.

- [ ] **Step 7: Review checkpoint**

Run:

~~~powershell
rg -n "rpa_api\.runner|sys\.executable" rpa_api\executor.py
git diff --check
~~~

Expected: executor contains no frozen-unsafe rpa_api.runner command. Do not commit.

---

### Task 4: Human-readable job workspace and metadata

**Files:**
- Create: **rpa_api/job_files.py**
- Modify: **rpa_api/app.py**
- Modify: **rpa_api/repository.py**
- Modify: **rpa_api/models.py**
- Create: **tests/api/test_job_files.py**
- Modify: **tests/api/test_app.py**
- Modify: **tests/api/test_repository.py**

**Interfaces:**
- Produces: **JobFiles(directory, metadata_path, log_path, control_path, artifacts_path)**
- Produces: **derive_flow_name(script_path: Path) -> str**
- Produces: **make_job_files(data_dir, job_id, flow_name, created_at) -> JobFiles**
- Produces: **write_job_metadata(...)** and **write_replay_header(...)**
- JobRepository.create_job accepts an explicit timezone-aware **created_at**

- [ ] **Step 1: Write failing path-sanitization and layout tests**

~~~python
def test_job_directory_contains_date_time_flow_and_short_uuid(self):
    created = datetime(2026, 7, 17, 15, 20, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    files = make_job_files(
        self.data_dir,
        "e648cf89-31dc-423a-90a3-5a28ae1db58a",
        "daily_report",
        created,
    )
    self.assertEqual(
        self.data_dir / "jobs" / "2026-07-17"
        / "15-20-30__daily_report__e648cf89",
        files.directory,
    )

def test_windows_invalid_flow_characters_are_replaced_and_length_is_bounded(self):
    safe = safe_component('a<>:"/\\|?*' + "x" * 200)
    self.assertNotRegex(safe, r'[<>:"/\\|?*]')
    self.assertLessEqual(len(safe), 64)
~~~

Add a collision test: if the preferred directory already exists for another full UUID, append more UUID characters until unique.

- [ ] **Step 2: Write failing API metadata tests**

After POST, assert:

~~~python
job = self.wait_for_status(created["job_id"], {"succeeded"})
job_dir = Path(job["log_path"]).parent if exposed_for_test else find_job_dir(created["job_id"])
metadata = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
self.assertEqual(created["job_id"], metadata["job_id"])
self.assertEqual("daily_report", metadata["flow_name"])
self.assertEqual(str(script.resolve()), metadata["resolved_script_path"])
self.assertIn("engine_version", metadata)
self.assertTrue((job_dir / "replay.log").read_text(encoding="utf-8").startswith("任务ID:"))
~~~

Do not expose internal log/control paths in the public API solely for this test; obtain them from the repository fixture.

- [ ] **Step 3: Run focused tests and verify RED**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_job_files tests.api.test_app tests.api.test_repository -v
~~~

Expected: missing job_files and current UUID-only layout mismatch.

- [ ] **Step 4: Implement safe job paths**

Use local timezone for directory labels and retain full UUID in SQLite/job.json:

~~~python
date_dir = created_at.astimezone().strftime("%Y-%m-%d")
time_text = created_at.astimezone().strftime("%H-%M-%S")
short_id = job_id.replace("-", "")[:8]
folder = f"{time_text}__{safe_component(flow_name)}__{short_id}"
~~~

Resolve the final directory and assert it remains under **data_dir\jobs** before creating it. Do not include mutable status in the directory name.

- [ ] **Step 5: Write job.json and replay header atomically**

Metadata fields:

~~~json
{
  "job_id": "full UUID",
  "flow_name": "daily_report",
  "requested_script": "daily_report",
  "resolved_script_path": "absolute run.py",
  "engine_version": "1.0.0",
  "created_at": "timezone-aware ISO timestamp"
}
~~~

Write job.json through a same-directory temporary file plus os.replace. Start replay.log with task ID, flow name, script path, Engine version, local start time, and a separator. Never include params.

- [ ] **Step 6: Make repository creation use one timestamp**

Change:

~~~python
create_job(..., created_at: datetime | None = None) -> ReplayJob
~~~

The API creates one timezone-aware timestamp, uses it for paths, metadata, and the database row, then notifies the scheduler. If repository creation fails, remove only the just-created empty job directory after verifying containment.

- [ ] **Step 7: Run focused tests and verify GREEN**

Run the Step 3 command. Expected: all job-file, app, and repository tests pass.

- [ ] **Step 8: Review checkpoint**

Inspect one temporary test job tree and run **git diff --check**. Confirm folder names are readable and params never appear in job.json/replay header. Do not commit.

---

### Task 5: Date-named logs and 15-day retention

**Files:**
- Create: **rpa/logging_utils.py**
- Create: **rpa_api/maintenance.py**
- Modify: **rpa/ui/toolbar.py**
- Modify: **rpa/engine_main.py**
- Modify: **rpa_api/app.py**
- Modify: **rpa_api/repository.py**
- Create: **tests/test_logging_utils.py**
- Create: **tests/api/test_maintenance.py**
- Modify: **tests/api/test_repository.py**

**Interfaces:**
- Produces: **DatedFileHandler(log_dir, prefix, date_provider=None)**
- Produces: **configure_dated_logging(log_dir, prefix) -> logging.Handler**
- Produces: **delete_dated_logs(log_dir, prefix, retention_days, now=None) -> list[Path]**
- Produces repository methods **list_terminal_before(cutoff)** and **delete_terminal_jobs(job_ids)**
- Produces: **RetentionWorker.run_once(now=None)**, **start()**, and **stop(timeout)**

- [ ] **Step 1: Write failing dated-log tests**

~~~python
def test_handler_writes_exact_date_filename_and_switches_at_midnight(self):
    clock = MutableDate(date(2026, 7, 17))
    handler = DatedFileHandler(self.log_dir, "api", date_provider=clock.today)
    logger = make_test_logger(handler)
    logger.info("first")
    clock.value = date(2026, 7, 18)
    logger.info("second")
    self.assertIn("first", (self.log_dir / "api-2026-07-17.log").read_text("utf-8"))
    self.assertIn("second", (self.log_dir / "api-2026-07-18.log").read_text("utf-8"))

def test_cleanup_keeps_exactly_fifteen_calendar_days(self):
    create_logs("api", dates=[date(2026, 7, 1), date(2026, 7, 2), date(2026, 7, 17)])
    removed = delete_dated_logs(
        self.log_dir, "api", retention_days=15,
        now=datetime(2026, 7, 17, 12, tzinfo=timezone.utc),
    )
    self.assertEqual(["api-2026-07-01.log"], [path.name for path in removed])
~~~

Define retention as deleting files/tasks whose terminal date is strictly earlier than local-date minus 15 days.

- [ ] **Step 2: Write failing task-retention tests**

Create succeeded/failed/cancelled/interrupted jobs older and newer than the cutoff plus queued/running jobs older than the cutoff. Assert only old terminal rows/directories are removed. Assert generated and flows are never inspected.

- Replace the current immediate-secret-clearing assertions with this approved retention contract:

~~~python
def test_terminal_job_keeps_private_params_until_retention_cleanup(self):
    created = self.create_job("first", params_rows=[{"secret": "value"}])
    self.repo.claim_next()
    self.repo.finish_job(created.id, JobStatus.SUCCEEDED, exit_code=0)
    self.assertEqual([{"secret": "value"}], self.repo.get_job(created.id).params_rows)
    self.assertEqual('[{"secret":"value"}]', self.raw_row(created.id)["params_json"])

def test_retention_deletes_old_terminal_row_and_its_private_params(self):
    old = self.create_finished_job("old", finished_at=self.cutoff - timedelta(seconds=1))
    self.worker.run_once(now=self.now)
    self.assertIsNone(self.repo.find_job(old.id))
~~~

Queued cancellation follows the same rule: status becomes cancelled but its private params remain until the 15-day task row is deleted. Public API serializers must continue omitting params.

- [ ] **Step 3: Run focused tests and verify RED**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m unittest tests.test_logging_utils tests.api.test_maintenance tests.api.test_repository -v
~~~

Expected: missing logging_utils/maintenance and repository retention methods.

- [ ] **Step 4: Implement the UTF-8 date handler**

On each emit:

~~~python
day = self._date_provider().isoformat()
path = self.log_dir / f"{self.prefix}-{day}.log"
if path != self._current_path:
    self._close_stream()
    self._stream = path.open("a", encoding="utf-8", newline="")
    self._current_path = path
self._stream.write(self.format(record) + "\n")
self._stream.flush()
~~~

Guard stream switching/writes with the handler lock. Configure API, uvicorn, and Engine loggers without duplicating handlers on repeated test/app creation.

- [ ] **Step 5: Move toolbar logging out of generated**

Replace generated/toolbar.log with the current **var/rpa_engine/logs/engine-YYYY-MM-DD.log**. The toolbar log panel resolves the current date file on each refresh; recording and manual replay child stdout append to the same dated Engine log.

Do not move recordings, run.py, params.json, recording.json, or screenshots into var.

- [ ] **Step 6: Implement terminal-job cleanup safely**

RetentionWorker.run_once:

1. Compute the UTC timestamp corresponding to local midnight at the 15-day cutoff.
2. Query only terminal rows older than the cutoff.
3. For every row, verify **log_path.parent.resolve().is_relative_to(data_dir / "jobs")**.
4. Remove the task directory if present.
5. Delete only the same terminal job IDs from SQLite.
6. Remove empty date directories.
7. Delete old API dated logs.
8. Log individual failures and continue; never fail service startup.

Run once at service startup and then after each local midnight. Engine logging performs its own dated-log cleanup at Engine startup and after a date switch.

Remove the existing **params_json = NULL** assignments from normal terminal transitions and queued cancellation. Keep params private in SQLite until **delete_terminal_jobs** removes the complete row at retention expiry. Recovery of abandoned running/cancelling rows may also keep params because the whole interrupted task remains subject to the same 15-day retention contract.

- [ ] **Step 7: Run focused tests and verify GREEN**

Run the Step 3 command. Expected: all logging, maintenance, and repository tests pass.

- [ ] **Step 8: Verify no service log leaks params**

Run API tests with a parameter containing **TOP_SECRET_TEST_VALUE**, then:

~~~powershell
rg -n "TOP_SECRET_TEST_VALUE" var tests -g '*.log'
~~~

Expected: no service-level log match. Temporary test databases contain private task params until the corresponding task row reaches retention expiry; public JSON, job.json, replay headers, and log files contain none.

- [ ] **Step 9: Review checkpoint**

Run **git diff --check** and confirm date filenames are exact **api-YYYY-MM-DD.log** and **engine-YYYY-MM-DD.log**. Do not commit.

---

### Task 6: Local API start, stop, status, and queued-job recovery

**Files:**
- Create: **rpa_api/instance.py**
- Modify: **rpa_api/__main__.py**
- Modify: **rpa_api/app.py**
- Modify: **rpa_api/repository.py**
- Modify: **rpa_api/scheduler.py**
- Create: **start-api.cmd**
- Create: **stop-api.cmd**
- Create: **status-api.cmd**
- Modify: **requirements.txt**
- Create: **tests/api/test_instance.py**
- Modify: **tests/api/test_repository.py**
- Modify: **tests/api/test_scheduler.py**
- Modify: **tests/api/test_startup.py**

**Interfaces:**
- RpaApi modes: **serve**, **start**, **stop**, **status**, and **--version**
- Produces: **InstanceInfo(pid, process_create_time, executable, token, started_at, host, port, version)**
- Produces: **InstanceController.acquire()**, **request_stop()**, **status()**, and **release()**
- Uses psutil only to validate exact PID/executable/create-time identity and terminate that validated tree after graceful timeout

- [ ] **Step 1: Write failing recovery tests for preserving queued jobs**

Replace the old all-nonterminal recovery expectation:

~~~python
def test_recovery_interrupts_running_and_cancelling_but_preserves_queued(self):
    running = self.create_job("running", params_rows=[{"value": 1}])
    self.repo.claim_next()
    self.repo.request_cancel(running.id)
    queued = self.create_job("queued", params_rows=[{"value": 2}])
    count = self.repo.recover_interrupted()
    self.assertEqual(1, count)
    self.assertEqual(JobStatus.QUEUED, self.repo.get_job(queued.id).status)
    self.assertEqual([{"value": 2}], self.repo.get_job(queued.id).params_rows)
    self.assertEqual(JobStatus.INTERRUPTED, self.repo.get_job(running.id).status)
~~~

Do not add a production-only claim-specific method; FIFO creation/claiming already produces the required states.

- [ ] **Step 2: Write failing instance-control tests**

Use mocked psutil processes and temporary files to prove:

- acquire rejects a live matching instance.
- acquire replaces a stale instance file.
- stop writes a token-matched shutdown request.
- stop never terminates a PID whose executable/create-time does not match.
- status reports PID, address, current job, queue length, and version.
- release removes only the instance owned by the same token.

~~~python
def test_stop_never_targets_reused_pid(self):
    write_instance(pid=123, executable=str(self.api_exe), create_time=100.0)
    fake_process = FakeProcess(pid=123, executable=str(self.other_exe), create_time=200.0)
    result = self.controller.request_stop(process_factory=lambda _pid: fake_process)
    self.assertEqual("stale", result.state)
    self.assertFalse(fake_process.terminated)
~~~

- [ ] **Step 3: Run focused tests and verify RED**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_instance tests.api.test_repository tests.api.test_scheduler tests.api.test_startup -v
~~~

Expected: missing instance module and queued recovery assertion failure.

- [ ] **Step 4: Change restart recovery**

Update repository recovery SQL to:

~~~sql
UPDATE replay_jobs
SET status = 'interrupted',
    finished_at = ?,
    error_code = 'SERVICE_RESTARTED',
    error_message = ?
WHERE status IN ('running', 'cancelling')
~~~

Do not update queued rows and do not clear params for any recovered row. Scheduler.start calls this before claiming queued work.

- [ ] **Step 5: Implement tokenized local instance control**

Use atomic JSON files under data_dir:

~~~text
api.instance.json
api.shutdown.request.json
~~~

Instance data includes a cryptographically random token. Validate a process using all three values: PID, normalized executable path, and psutil create_time. A stop request contains the same token. The serving process polls the request; mismatched or stale requests are ignored and logged.

Add:

~~~text
psutil>=5.9,<8
~~~

to requirements.txt and ensure it is bundled later.

- [ ] **Step 6: Replace uvicorn.run with a controllable Server**

RpaApi.serve constructs:

~~~python
server = uvicorn.Server(
    uvicorn.Config(
        create_app(config),
        host=config.host,
        port=config.port,
        log_config=None,
    )
)
monitor = ShutdownMonitor(instance_controller, on_stop=lambda: setattr(server, "should_exit", True))
monitor.start()
try:
    server.run()
finally:
    monitor.stop(timeout=2)
    instance_controller.release()
~~~

The FastAPI lifespan stops accepting new requests, stops the scheduler with **shutdown_grace_seconds**, interrupts the current job, flushes logs/database state, and leaves queued rows intact.

- [ ] **Step 7: Implement start/stop/status subcommands**

- **start** launches the same frozen RpaApi.exe with **serve** using a hidden detached Windows process; source mode launches **python -m rpa_api serve**. Wait for a matching instance file and successful health check up to shutdown_grace_seconds. Return nonzero and a Chinese error on failure.
- **stop** writes the tokenized request and waits for clean exit. After the grace period, revalidate process identity, terminate children then parent, and report forced shutdown.
- **status** validates the instance, reads current/queued counts from SQLite, and prints PID, URL, start time, version, current job, and queue size.

No mode exposes a remote shutdown HTTP route.

- [ ] **Step 8: Add root CMD wrappers**

Use script-relative paths and preserve spaces/Chinese paths:

~~~bat
@echo off
setlocal
"%~dp0app\RpaApi.exe" start --config "%~dp0config\rpa_api.json"
if errorlevel 1 pause
exit /b %errorlevel%
~~~

Create equivalent stop and status wrappers. status-api.cmd pauses so double-click users can read the result. Save all CMD files as UTF-8 without BOM.

- [ ] **Step 9: Run focused tests and verify GREEN**

Run the Step 3 command. Expected: all instance, recovery, scheduler, and startup tests pass.

- [ ] **Step 10: Run source-mode lifecycle smoke**

With a temporary config/port:

~~~powershell
.\.venv\Scripts\python.exe -m rpa_api start --config <temp-config>
.\.venv\Scripts\python.exe -m rpa_api status --config <temp-config>
Invoke-RestMethod http://127.0.0.1:<temp-port>/health
.\.venv\Scripts\python.exe -m rpa_api stop --config <temp-config>
~~~

Expected: start returns, status reports running, health is healthy, stop exits cleanly, and no Python child remains.

- [ ] **Step 11: Review checkpoint**

Verify there is no **/shutdown** route, no taskkill by executable name, and no firewall/scheduled-task/service mutation. Run **git diff --check**. Do not commit.

---

### Task 7: Versioning, PyInstaller Engine/Full builds, and ZIP verification

**Files:**
- Create: **VERSION**
- Create: **rpa/version.py**
- Modify: **rpa/__init__.py**
- Create: **requirements-build.txt**
- Create: **packaging/rpa_engine.spec**
- Create: **packaging/rpa_full.spec**
- Create: **packaging/verify_package.ps1**
- Create: **build.ps1**
- Modify: **.gitignore**
- Create: **tests/test_packaging_contract.py**

**Interfaces:**
- Produces: **read_version(root=None) -> BuildVersion**
- Build commands: **.\build.ps1 -Target Engine** and **.\build.ps1 -Target Full**
- Produces ZIPs **RpaPortable-Engine-VERSION-win-x64.zip** and **RpaPortable-Full-VERSION-win-x64.zip**

- [ ] **Step 1: Write failing packaging-contract tests**

Tests inspect committed files and assert:

~~~python
def test_full_spec_defines_both_executables_in_one_collect(self):
    text = Path("packaging/rpa_full.spec").read_text(encoding="utf-8")
    self.assertIn('name="RpaEngine"', text)
    self.assertIn('name="RpaApi"', text)
    self.assertEqual(1, text.count("COLLECT("))
    self.assertNotIn("onefile", text.lower())

def test_build_targets_and_release_names_are_stable(self):
    text = Path("build.ps1").read_text(encoding="utf-8")
    self.assertIn('ValidateSet("Engine", "Full")', text)
    self.assertIn("RpaPortable-$Target-$version-win-x64.zip", text)

def test_runtime_artifacts_are_ignored(self):
    ignored = Path(".gitignore").read_text(encoding="utf-8")
    for item in ("/build/", "/dist/", "/release/"):
        self.assertIn(item, ignored)
~~~

Also assert build requirements include PyInstaller and every new text artifact has no UTF-8 BOM.

- [ ] **Step 2: Run packaging-contract tests and verify RED**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m unittest tests.test_packaging_contract -v
~~~

Expected: missing VERSION, spec, build script, and build requirements.

- [ ] **Step 3: Add build-only requirements and version reader**

requirements-build.txt:

~~~text
-r requirements.txt
pyinstaller>=6.21,<7
~~~

VERSION source template:

~~~text
version=1.0.0
build_date=development
platform=source
source_commit=development
~~~

BuildVersion parsing rejects a missing/empty version and defaults non-release metadata only in source mode. RpaApi and RpaEngine job metadata use this reader instead of hard-coded versions.

- [ ] **Step 4: Implement Engine spec**

The Engine spec must:

- Analyze rpa/engine_main.py.
- Use **console=False** for RpaEngine.exe.
- Collect rpa submodules and required uiautomation/OpenCV/Pillow/pywinauto/pywin32 data and hidden imports.
- Set **excludes=["fastapi", "uvicorn", "starlette", "rpa_api"]** on the Engine-only Analysis so its ZIP contains only Engine capabilities.
- Use **exclude_binaries=True** and one COLLECT named **app**.

Core shape:

~~~python
engine_analysis = Analysis(
    ["rpa/engine_main.py"],
    pathex=[str(PROJECT_ROOT)],
    hiddenimports=ENGINE_HIDDEN_IMPORTS,
    datas=ENGINE_DATAS,
)
engine_pyz = PYZ(engine_analysis.pure)
engine_exe = EXE(
    engine_pyz,
    engine_analysis.scripts,
    [],
    exclude_binaries=True,
    name="RpaEngine",
    console=False,
)
bundle = COLLECT(
    engine_exe,
    engine_analysis.binaries,
    engine_analysis.datas,
    name="app",
)
~~~

- [ ] **Step 5: Implement Full shared-dependency spec**

Create Engine and API analyses, apply PyInstaller MERGE so duplicate modules/binaries are shared, create Engine console=False and API console=True executables, and put both plus the union of binaries/datas into exactly one COLLECT named app.

The Full artifact must contain:

~~~text
app\RpaEngine.exe
app\RpaApi.exe
app\_internal\
~~~

Do not generate two separate _internal directories.

- [ ] **Step 6: Implement build.ps1 staging**

Parameters:

~~~powershell
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Engine", "Full")]
    [string]$Target,
    [string]$Version
)
~~~

Behavior:

1. Resolve and verify repository root and **.venv\Scripts\python.exe**.
2. Refuse a non-Windows or non-64-bit build.
3. Install/verify requirements-build.txt only when explicitly requested by a switch; default build never silently mutates the venv.
4. Create isolated build/dist/release staging paths.
5. Generate staged VERSION from requested/root version, current local build time, **windows-x64**, and **git rev-parse --short HEAD**.
6. Run PyInstaller with **--noconfirm --clean** and the selected spec.
7. Stage config examples, empty generated/flows/var directories, relevant CMD files, VERSION, and README. Include docs/PACKAGING.md when it exists; Task 7 preliminary build smoke may run before that guide is created, while Task 8 final rebuild and verifier require it.
8. For Engine omit API executable/config/scripts/var\rpa_api.
9. For Full include both executables and all API files.
10. Compress to **release\RpaPortable-$Target-$version-win-x64.zip**.
11. Never edit root VERSION or user runtime directories during a build.

- [ ] **Step 7: Implement package verifier**

verify_package.ps1 must:

- Fail if required files/directories for the selected target are absent.
- Fail if source **.py**, **.pyc**, venv, absolute **D:\git\rpa-py**, or secrets appear outside _internal where they do not belong.
- Run a no-op flow through packaged RpaEngine.exe run-job and assert replay.log success.
- For Full choose a free localhost port, write a temporary package config, run start/status/health/stop, and assert clean exit.
- Verify target operation without putting the build-machine Python directory on PATH.
- Verify all staged text files are strict UTF-8 without BOM.

- [ ] **Step 8: Run packaging-contract tests and verify GREEN**

Run the Step 2 command. Expected: all packaging-contract tests pass.

- [ ] **Step 9: Build and verify Engine**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\build.ps1 -Target Engine
.\packaging\verify_package.ps1 -Target Engine -PackagePath .\release\RpaPortable-Engine-1.0.0-win-x64.zip
~~~

Expected: build exit 0, verifier exit 0, RpaEngine.exe opens in GUI smoke/manual step and internal no-op run-job succeeds.

- [ ] **Step 10: Build and verify Full**

Run:

~~~powershell
.\build.ps1 -Target Full
.\packaging\verify_package.ps1 -Target Full -PackagePath .\release\RpaPortable-Full-1.0.0-win-x64.zip
~~~

Expected: one app directory contains both EXEs and one _internal; API lifecycle and no-op job smoke pass.

- [ ] **Step 11: Review checkpoint**

Run:

~~~powershell
git status --short
git diff --check
~~~

Confirm build, dist, release, generated, and var artifacts are ignored and HANDOFF.md remains untouched. Do not commit.

---

### Task 8: Packaging guide, user documentation, and complete regression verification

**Files:**
- Create: **docs/PACKAGING.md**
- Modify: **README.md**
- Modify: **docs/superpowers/specs/2026-07-17-rpa-portable-packaging-distribution-design.md** only if implementation reveals an approved factual correction
- Modify tests from Tasks 1–7 only to fix real implementation/test defects, not to weaken assertions

**Interfaces:**
- Documents the exact build, first deployment, recording, manual publication, API replay, lifecycle, logs, retention, upgrade, rollback, and troubleshooting contracts

- [ ] **Step 1: Write the complete packaging guide**

docs/PACKAGING.md must contain these exact top-level sections:

~~~text
1. 构建机要求
2. 使用现有 .venv 构建
3. Engine 与 Full 构建命令
4. 发布包目录说明
5. 无 Python 目标机首次部署
6. RpaEngine 录制、生成和人工回放
7. generated 测试与 flows 人工发布
8. RpaApi 启动、状态与停止
9. API 请求示例
10. 任务目录、日志与 15 天保留
11. 手工升级、数据库备份与回退
12. 干净 Windows x64 验收清单
13. 杀毒软件、DLL、OCR、端口与路径排障
~~~

State explicitly that the deployment machine must have an interactive logged-in desktop session, but the application does not configure login, startup, scheduled tasks, services, or firewall.

- [ ] **Step 2: Update README quick starts**

Keep source-mode commands and add:

~~~powershell
.\build.ps1 -Target Engine
.\build.ps1 -Target Full
~~~

Document the portable directory, double-click Engine behavior, manual generated-to-flows copy, three API CMD scripts, remote URL using deployment IP, and the no-auth trusted-LAN warning. Link to docs/PACKAGING.md and the design.

- [ ] **Step 3: Run all unit/API tests**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test*.py" -v
~~~

Expected: all tests pass with no hangs and no real desktop input.

- [ ] **Step 4: Run every existing regression smoke suite**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m tests.smoke_model
.\.venv\Scripts\python.exe -m tests.smoke_worker
.\.venv\Scripts\python.exe -m tests.smoke_runtime
.\.venv\Scripts\python.exe -m tests.smoke_generate
.\.venv\Scripts\python.exe -m tests.smoke_hotkey
.\.venv\Scripts\python.exe -m tests.smoke_image_ocr
~~~

Expected: every suite reports success. Stop and diagnose any regression before proceeding.

- [ ] **Step 5: Compile and strict encoding verification**

Run:

~~~powershell
.\.venv\Scripts\python.exe -m compileall rpa rpa_api tests
git diff --check
~~~

Then byte-scan every added/modified text file and fail if bytes start with **EF BB BF** or strict UTF-8 decoding fails. Expected: compilation succeeds, no whitespace errors, zero BOM files.

- [ ] **Step 6: Rebuild both release targets from a clean build directory**

Run:

~~~powershell
.\build.ps1 -Target Engine
.\build.ps1 -Target Full
~~~

Expected: both versioned ZIPs are recreated without relying on previous build/dist output.

- [ ] **Step 7: Run both package verifiers**

Run verify_package.ps1 against both ZIPs. Expected: structure, internal Engine no-op replay, Full API start/status/health/job/stop, UTF-8, and no-build-Python checks all pass.

- [ ] **Step 8: Perform the interactive desktop acceptance checklist**

On a clean Windows x64 machine without Python/source/venv:

1. Extract Full to a user-writable path containing spaces and Chinese.
2. Double-click RpaEngine.exe and verify only the toolbar remains.
3. Record one safe action and verify a complete generated package.
4. Manually replay it.
5. Copy the whole package to flows under a readable name.
6. Start API, submit by flow name from another LAN machine, poll/log, and stop.
7. Submit a running plus queued job, stop API, verify running becomes interrupted, restart, and verify queued continues.
8. Confirm readable job directory and dated UTF-8 logs.
9. Replace app with a newer build and verify config/generated/flows/var survive.

Record the target OS version, ZIP hash, results, and any antivirus prompt in the release notes.

- [ ] **Step 9: Final requirements audit**

Compare every section of the approved design against Tasks 1–8 and produce a checklist. Verify there is no unimplemented design requirement, no added remote shutdown/auth/upload/autostart scope, and no unresolved marker text.

- [ ] **Step 10: Final review checkpoint**

Run:

~~~powershell
git branch --show-current
git status --short
git diff --stat
git diff --check
~~~

Report the exact branch, changed files, fresh test/build/package evidence, release ZIP paths and hashes, manual clean-machine items still pending, and residual risks. Do not commit without explicit user authorization.
