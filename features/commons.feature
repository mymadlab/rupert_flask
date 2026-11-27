Feature: Common/shared functionality

	Scenario: Open a configuration file
		Given a configuration file is passed at start up
		When we open the configuration file
		Then the configuration file should be loaded
	 
	Scenario: Check hello world
		Given a request for hello
		When we process the request
		Then text returned should contain "Hello World!"
	
	Scenario: Save a JSON file
		Given a JSON file needs to be saved
		When we save the JSON file
		Then the JSON file should be saved

	Scenario: Log successful HTTP access
		Given a request for hello
		When we process the request
		Then the Flask access log should contain "method=GET path=/hello status=200"

	Scenario: Log HTTP errors
		Given a request for /missing
		When we process the request
		Then the Flask error log should contain "HTTP_ERROR"
	
