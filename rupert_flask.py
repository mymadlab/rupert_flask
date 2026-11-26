"""Rupert Flask interface for APIs and browser clients."""

# pylint: disable=global-statement

import json
import logging
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

try:
	import fcntl
except ImportError:
	fcntl = None

from beartype import beartype
from flask import Flask, Response
from rupert_prosumer import RupertProsumer


LOGGER = logging.getLogger(__name__)
VALID_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")

actions_dir: Path
prosumer: RupertProsumer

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

	actions_dir = Path(_require_env_var("RUPERT_ACTIONS_DIR")).expanduser().resolve()
	config_json = _require_env_var("RUPERT_CONFIG_JSON")
	prosumer = RupertProsumer(config_json)

	flask_app = Flask(__name__)
	return flask_app

app = create_app()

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
		LOGGER.exception("Invalid action profile for type=%s name=%s", action_type, name)
		return Response("Invalid action profile", mimetype="text/plain", status=500)
	except ValueError:
		LOGGER.exception("Invalid action profile for type=%s name=%s", action_type, name)
		return Response("Invalid action profile", mimetype="text/plain", status=400)
	except FileNotFoundError:
		return Response("Action profile not found", mimetype="text/plain", status=404)
	except (KeyError, TypeError):
		LOGGER.exception("Invalid action profile for type=%s name=%s", action_type, name)
		return Response("Invalid action profile", mimetype="text/plain", status=500)

	try:
		await run_actions(actions)
	except (ValueError, KeyError, TypeError):
		LOGGER.exception("Invalid action execution for type=%s name=%s", action_type, name)
		return Response("Invalid action payload", mimetype="text/plain", status=400)
	except OSError:
		LOGGER.exception("Action resource unavailable for type=%s name=%s", action_type, name)
		return Response("Action resource unavailable", mimetype="text/plain", status=503)
	except Exception:  # pylint: disable=broad-exception-caught
		LOGGER.exception("Action execution failed for type=%s name=%s", action_type, name)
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
