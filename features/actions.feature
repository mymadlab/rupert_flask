Feature: Actions
	As a user of the Rupert Audio Player
	I want to be able to play a playlist of tracks
	So that I can enjoy my music without having to manually select each track

	Scenario: Send a action
		Given a request for /api/action/testing/simple
		When we process the request
		Then a message should be sent to the flask.testing topic
		Then the response should contain "Action received: testing/simple"

	Scenario: Reject an out-of-range state index
		Given a state profile has a current index outside its actions
		When we cycle the invalid state profile
		Then the state cycle should reject the out-of-range index

	Scenario: Hide action execution exception details
		Given action execution raises an error containing sensitive details
		When we process the request
		Then the response should not expose the internal error

	Scenario: Keep state unchanged when the selected entry is malformed
		Given a state profile contains a malformed selected entry
		When we cycle the malformed state profile
		Then the state cycle should reject the malformed entry
		Then the malformed state profile should remain unchanged

	Scenario: Reject an expected state execution error
		Given action execution raises a state validation error
		When we process the request
		Then the response should contain "Invalid action payload"
		Then the response should not expose the internal error
		Then the response status should be 400

	Scenario: Report an unavailable action resource
		Given action execution raises an unavailable resource error
		When we process the request
		Then the response should contain "Action resource unavailable"
		Then the response should not expose the internal error
		Then the response status should be 503

	Scenario: Reject state locking on an unsupported platform
		Given Unix file locking is unavailable
		When we enter the state mutation lock
		Then the lock should report Unix-only support

	Scenario: Hide invalid profile validation details
		Given action profile loading raises a validation error
		When we process the request
		Then the response should contain "Invalid action profile"
		Then the response should not expose the internal error
		Then the response status should be 400
	
