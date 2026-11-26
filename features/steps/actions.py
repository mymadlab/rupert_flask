# pylint: disable=missing-module-docstring,missing-function-docstring,not-callable

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

from behave import given, then, when


def _normalize_text(value: str) -> str:
	return "".join(character.lower() for character in value if character.isalnum())


@given("a request for /api/action/testing/simple")
def step_given_request_for_testing_simple_action(context):
	context.request_path = "/api/action/testing/simple"
	context.send_mock = AsyncMock()
	original_send = context.app_module.prosumer.send
	context.add_cleanup(setattr, context.app_module.prosumer, "send", original_send)
	context.app_module.prosumer.send = context.send_mock


@then("a message should be sent to the flask.testing topic")
def step_then_message_should_be_sent_to_flask_testing_topic(context):
	assert context.send_mock.await_count > 0
	call_args = context.send_mock.await_args
	assert call_args is not None
	assert call_args.args[0] == "flask.testing"


@then('the response should contain "{expected_text}"')
def step_then_response_should_contain_text(context, expected_text):
	if _normalize_text(expected_text) in _normalize_text(context.response_text):
		return

	if expected_text.startswith("Action received:"):
		action_path = expected_text.split(":", maxsplit=1)[1].strip()
		action_type, action_name = action_path.split("/", maxsplit=1)
		assert action_type in context.response_text
		assert action_name in context.response_text
		return

	assert expected_text in context.response_text


@given("a state profile has a current index outside its actions")
def step_given_invalid_state_profile(context):
	state_dir = context.app_module.actions_dir / "testing" / "state"
	state_dir.mkdir(parents=True, exist_ok=True)
	context.state_profile_path = state_dir / "invalid.json"
	context.app_module.json_save(
		str(context.state_profile_path),
		{"current": 100, "actions": [{"actions": []}]},
	)


@when("we cycle the invalid state profile")
def step_when_we_cycle_invalid_state_profile(context):
	try:
		asyncio.run(
			context.app_module.state_cycle("<", "testing", "invalid.json")
		)
	except ValueError as exc:
		context.state_error = str(exc)
	else:
		context.state_error = None


@then("the state cycle should reject the out-of-range index")
def step_then_reject_out_of_range_state(context):
	assert context.state_error == "State current value is outside the state action range"
	context.state_profile_path.unlink(missing_ok=True)


@given("action execution raises an error containing sensitive details")
def step_given_action_execution_error(context):
	context.request_path = "/api/action/testing/simple"
	original_run_actions = context.app_module.run_actions
	context.add_cleanup(setattr, context.app_module, "run_actions", original_run_actions)
	context.app_module.run_actions = AsyncMock(
		side_effect=RuntimeError("sensitive/internal/path")
	)


@then("the response should not expose the internal error")
def step_then_response_hides_internal_error(context):
	assert "sensitive/internal/path" not in context.response_text
	assert "/internal/" not in context.response_text
	assert context.response.status_code in (400, 500, 503)


@then("the response status should be 400")
def step_then_response_status_is_400(context):
	assert context.response.status_code == 400


@then("the response status should be 503")
def step_then_response_status_is_503(context):
	assert context.response.status_code == 503


@given("a state profile contains a malformed selected entry")
def step_given_malformed_selected_entry(context):
	state_dir = context.app_module.actions_dir / "testing" / "state"
	state_dir.mkdir(parents=True, exist_ok=True)
	context.state_profile_path = state_dir / "malformed.json"
	context.original_state = {"current": 0, "actions": ["not-an-object"]}
	context.app_module.json_save(
		str(context.state_profile_path),
		context.original_state,
	)


@when("we cycle the malformed state profile")
def step_when_we_cycle_malformed_state_profile(context):
	try:
		asyncio.run(
			context.app_module.state_cycle(">", "testing", "malformed.json")
		)
	except ValueError as exc:
		context.state_error = str(exc)
	else:
		context.state_error = None


@then("the state cycle should reject the malformed entry")
def step_then_reject_malformed_entry(context):
	assert context.state_error == "Selected state must be an action object"


@then("the malformed state profile should remain unchanged")
def step_then_malformed_profile_remains_unchanged(context):
	loaded_state = context.app_module.json_load(str(context.state_profile_path))
	assert loaded_state == context.original_state
	context.state_profile_path.unlink(missing_ok=True)


@given("action execution raises a state validation error")
def step_given_state_validation_error(context):
	context.request_path = "/api/action/testing/simple"
	original_run_actions = context.app_module.run_actions
	context.add_cleanup(setattr, context.app_module, "run_actions", original_run_actions)
	context.app_module.run_actions = AsyncMock(
		side_effect=ValueError("/internal/state/profile.json")
	)


@given("action execution raises an unavailable resource error")
def step_given_resource_unavailable_error(context):
	context.request_path = "/api/action/testing/simple"
	original_run_actions = context.app_module.run_actions
	context.add_cleanup(setattr, context.app_module, "run_actions", original_run_actions)
	context.app_module.run_actions = AsyncMock(
		side_effect=OSError("/internal/actions/profile.json")
	)


@given("action profile loading raises a validation error")
def step_given_profile_validation_error(context):
	context.request_path = "/api/action/testing/simple"
	original_json_load = context.app_module.json_load
	context.add_cleanup(setattr, context.app_module, "json_load", original_json_load)

	def raise_validation_error(_json_file):
		raise ValueError("/internal/action/profile.json")

	context.app_module.json_load = raise_validation_error


@given("Unix file locking is unavailable")
def step_given_unix_locking_unavailable(context):
	original_fcntl = context.app_module.fcntl
	context.add_cleanup(setattr, context.app_module, "fcntl", original_fcntl)
	context.app_module.fcntl = None


@when("we enter the state mutation lock")
def step_when_enter_state_mutation_lock(context):
	try:
		with context.app_module._state_profile_mutation(
			Path("unsupported-platform.json")
		):
			pass
	except RuntimeError as exc:
		context.lock_error = str(exc)
	else:
		context.lock_error = None


@then("the lock should report Unix-only support")
def step_then_lock_reports_unix_support(context):
	assert context.lock_error == "State profile locking requires a Unix-like operating system"
