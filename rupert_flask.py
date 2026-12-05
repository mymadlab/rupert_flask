"""Rupert Flask interface for APIs and browser clients."""

# pylint: disable=global-statement

import atexit
import json
import os
import re
import tempfile
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

try:
	import fcntl
except ImportError:
	fcntl = None

from beartype import beartype
from flask import Flask, Response, g, request
from flask.signals import got_request_exception
from rupert_logger import RupertLogger
from rupert_prosumer import RupertProsumer


VALID_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")

actions_dir: Path
prosumer: RupertProsumer
error_logger: RupertLogger
access_logger: RupertLogger


def _logger_config(filename: str, level: str) -> dict:
	"""Build an isolated RupertLogger config from the shared prosumer logging settings."""
	base = dict(prosumer.config.get("logging", {}))
	base["level"] = level
	base["rotation"] = base.get("rotation")
	base["retention"] = base.get("retention")
	log_directory = base.get("log_directory")
	if log_directory:
		base["log_file"] = str(Path(log_directory).expanduser() / filename)
	else:
		base_log_file = base.get("log_file")
		if base_log_file:
			base["log_file"] = str(
				Path(base_log_file).expanduser().with_name(filename)
			)
		else:
			base["log_file"] = filename
	return base


def _close_loggers() -> None:
	"""Close Flask log sinks during process shutdown."""
	for logger in (globals().get("access_logger"), globals().get("error_logger")):
		if logger is not None:
			logger.close()


def _log_error(message: str) -> None:
	"""Write an error through the configured RupertLogger."""
	error_logger.error(message)

def _require_env_var(name: str) -> str:
	"""Return the required environment variable value or raise a clear error."""
	value = os.getenv(name)
	if not value:
		raise RuntimeError(f"Missing required environment variable: {name}")
	return value


def _validated_segment(value: str, field_name: str) -> str:
	"""Validate a URL segment used to build action profile paths."""
	if not VALID_SEGMENT_PATTERN.fullmatch(value):
		raise ValueError(f"Invalid {field_name}: only letters, numbers, '_' and '-' are allowed")
	return value


def _resolve_action_profile_path(action_type: str, name: str) -> Path:
	"""Resolve and validate an action profile path under the configured actions directory."""
	resolved_base = actions_dir.resolve()
	action_type_segment = _validated_segment(action_type, "action_type")
	name_segment = _validated_segment(name, "name")
	profile_path = (resolved_base / action_type_segment / f"{name_segment}.json").resolve()
	if resolved_base not in profile_path.parents:
		raise ValueError("Invalid action profile path")
	return profile_path


def _resolve_state_profile_path(category: str, state_file: str) -> Path:
	"""Resolve a state JSON file strictly beneath the configured actions directory."""
	category_segment = _validated_segment(category, "category")
	stem = Path(state_file).stem
	if (Path(state_file).name != state_file or state_file != f"{stem}.json"
			or not stem or not re.fullmatch(r"[A-Za-z0-9_-]+", stem)):
		raise ValueError("Invalid state_file: only an <name>.json state profile is allowed")
	profile_path = (
		actions_dir.resolve() / category_segment / "state" / state_file
	).resolve()
	if actions_dir.resolve() not in profile_path.parents:
		raise ValueError("Invalid state profile path")
	return profile_path


@contextmanager
def _state_profile_mutation(profile_path: Path) -> Iterator[None]:
	"""Serialize state profile mutations across processes and threads."""
	if fcntl is None:
		raise RuntimeError("State profile locking requires a Unix-like operating system")
	lock_path = profile_path.with_name(f".{profile_path.name}.lock")
	lock_path.parent.mkdir(parents=True, exist_ok=True)
	with open(lock_path, "a+", encoding="utf-8") as lock_file:
		fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
		try:
			yield
		finally:
			fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

@beartype
def json_load(json_file: str) -> dict:
	"""
	Load and return contents of a JSON file.
	"""
	with open(json_file, "r", encoding="utf-8") as contents:
		return json.load(contents)

@beartype
def json_save(json_file: str, contents: dict) -> None:
	"""Atomically write JSON contents to a file."""
	path = Path(json_file)
	temporary_path = None
	try:
		with tempfile.NamedTemporaryFile(
			mode="w",
			encoding="utf-8",
			dir=path.parent,
			prefix=f".{path.name}.",
			suffix=".tmp",
			delete=False,
		) as outfile:
			temporary_path = Path(outfile.name)
			json.dump(contents, outfile)
			outfile.flush()
			os.fsync(outfile.fileno())
		os.replace(temporary_path, path)
	finally:
		if temporary_path is not None:
			temporary_path.unlink(missing_ok=True)

@beartype
async def run_actions(actions: list[dict[str, Any]]) -> None:
	"""
	Run a list of actions.
	"""
	for action in actions:
		action_payload = action.get("action", {})
		if action_payload.get("action_type") == "state":
			state_type = action_payload.get("state_type")
			if state_type == "cycle":
				await state_cycle(
					action_payload["navigate"],
					action_payload["category"],
					action_payload["file"],
				)
			elif state_type == "cycle_set":
				state_cycle_set(
					action_payload["current"],
					action_payload["category"],
					action_payload["file"],
				)
		else:
			await send_action(action["topic"], action_payload)

@beartype
async def send_action(topic: str, action_dict: dict) -> None:
	"""
	Send an action to a specified topic.
	"""
	await prosumer.send(topic, json.dumps(action_dict).encode('utf-8'))

@beartype
async def state_cycle(navigate: str, category: str, state_file: str) -> None:
	"""Cycle through a state profile and execute the selected action list."""
	if navigate not in ('>', '<'):
		raise ValueError("navigate must be '>' or '<'")
	profile_path = _resolve_state_profile_path(category, state_file)
	with _state_profile_mutation(profile_path):
		state = json_load(str(profile_path))
		if not isinstance(state.get("current"), int) or isinstance(state["current"], bool):
			raise ValueError("State current value must be an integer")
		actions = state.get("actions")
		if not isinstance(actions, list) or not actions:
			raise ValueError("State actions must be a non-empty list")
		if not 0 <= state["current"] < len(actions):
			raise ValueError("State current value is outside the state action range")
		if navigate == ">":
			next_current = state["current"] + 1 if state["current"] + 1 < len(actions) else 0
		else:
			next_current = state["current"] - 1 if state["current"] - 1 >= 0 else len(actions) - 1
		selected_state = actions[next_current]
		if not isinstance(selected_state, dict):
			raise ValueError("Selected state must be an action object")
		selected_actions = selected_state.get("actions", [])
		if not isinstance(selected_actions, list):
			raise ValueError("Selected state actions must be a list")
		state["current"] = next_current
		json_save(str(profile_path), state)
	await run_actions(selected_actions)

@beartype
def state_cycle_set(new_current: int, category: str, state_file: str) -> None:
	"""Set the current state in a validated state profile."""
	if not isinstance(new_current, int) or isinstance(new_current, bool):
		raise ValueError("new_current must be an integer")
	profile_path = _resolve_state_profile_path(category, state_file)
	with _state_profile_mutation(profile_path):
		state = json_load(str(profile_path))
		actions = state.get("actions")
		if not isinstance(actions, list) or not actions:
			raise ValueError("State actions must be a non-empty list")
		if not 0 <= new_current < len(actions):
			raise ValueError("new_current is outside the state action range")
		state["current"] = new_current
		json_save(str(profile_path), state)


def create_app() -> Flask:  # pylint: disable=global-statement
	"""Create and configure the Flask application."""
	global actions_dir
	global prosumer
	global access_logger
	global error_logger

	actions_dir = Path(_require_env_var("RUPERT_ACTIONS_DIR")).expanduser().resolve()
	config_json = _require_env_var("RUPERT_CONFIG_JSON")
	prosumer = RupertProsumer(config_json)
	error_logger = RupertLogger(_logger_config("rupert-flask.error.log", "ERROR"))
	access_logger = RupertLogger(_logger_config("rupert-flask.access.log", "INFO"))

	flask_app = Flask(__name__)

	@flask_app.before_request
	def start_access_timer() -> None:
		g.rupert_request_started = time.perf_counter()

	@flask_app.after_request
	def log_access(response: Response) -> Response:
		started = getattr(g, "rupert_request_started", None)
		duration_ms = 0 if started is None else round((time.perf_counter() - started) * 1000, 3)
		access_logger.info(
			f"ACCESS method={request.method} path={request.path} "
			f"status={response.status_code} remote={request.remote_addr or '-'} "
			f"duration_ms={duration_ms}"
		)
		if response.status_code >= 400:
			_log_error(
				f"HTTP_ERROR method={request.method} path={request.path} "
				f"status={response.status_code}"
			)
		return response

	def log_request_exception(_sender, exception=None, **_kwargs) -> None:
		detail = traceback.format_exc()
		_log_error(
			f"UNCAUGHT_EXCEPTION type={type(exception).__name__ if exception is not None else 'Exception'} "
			f"path={request.path}\n{detail}"
		)

	got_request_exception.connect(log_request_exception, flask_app)
	return flask_app

app = create_app()
atexit.register(_close_loggers)

# Media
# Static
@beartype
@app.route("/master")
def master() -> Response:
	"""
	Display media player controls for a specific room
	"""
	html = "<html><head><title>Media Player Controls</title></head><body>"
	html += "<h1>Media Player Controls for Room: Master</h1>"
	html += "<p style=\"font-size: 350%;\"><a href='/api/action/master/sleep'>Play Sleep</a></p>"
	html += "<p style=\"font-size: 350%;\"><a href='/api/action/master/pause'>Pause</a></p>"
	html += "</body></html>"
	return Response(html, mimetype="text/html")

# API's
@beartype
@app.route("/api/action/<action_type>/<name>")
async def api_action(action_type: str, name: str) -> Response:
	"""
	Run an action profile based on action type and name.
	"""
	try:
		profile_path = _resolve_action_profile_path(action_type, name)
		profile = json_load(str(profile_path))
		actions = profile["actions"]
	except json.JSONDecodeError:
		_log_error(
			f"INVALID_ACTION_PROFILE type={action_type} name={name}\n"
			f"{traceback.format_exc()}"
		)
		return Response("Invalid action profile", mimetype="text/plain", status=500)
	except ValueError:
		_log_error(
			f"INVALID_ACTION_PROFILE type={action_type} name={name}\n"
			f"{traceback.format_exc()}"
		)
		return Response("Invalid action profile", mimetype="text/plain", status=400)
	except FileNotFoundError:
		return Response("Action profile not found", mimetype="text/plain", status=404)
	except (KeyError, TypeError):
		_log_error(
			f"INVALID_ACTION_PROFILE type={action_type} name={name}\n"
			f"{traceback.format_exc()}"
		)
		return Response("Invalid action profile", mimetype="text/plain", status=500)

	try:
		await run_actions(actions)
	except (ValueError, KeyError, TypeError):
		_log_error(
			f"INVALID_ACTION_EXECUTION type={action_type} name={name}\n"
			f"{traceback.format_exc()}"
		)
		return Response("Invalid action payload", mimetype="text/plain", status=400)
	except OSError:
		_log_error(
			f"ACTION_RESOURCE_UNAVAILABLE type={action_type} name={name}\n"
			f"{traceback.format_exc()}"
		)
		return Response("Action resource unavailable", mimetype="text/plain", status=503)
	except Exception:  # pylint: disable=broad-exception-caught
		_log_error(
			f"ACTION_EXECUTION_FAILED type={action_type} name={name}\n"
			f"{traceback.format_exc()}"
		)
		return Response("Action execution failed", mimetype="text/plain", status=500)
	return Response(
		f"Running action of Type: {action_type} Name: {name}",
		mimetype="text/plain",
	)

@beartype
@app.route("/hello")
def hello() -> Response:
	"""
	Hello check to confirm the API is working.
	"""
	return Response("Hello, world!", mimetype="text/plain")
