from unittest.mock import patch

from cli import HermesCLI


def test_plugin_command_receives_cli_context(capsys):
    cli = HermesCLI.__new__(HermesCLI)
    cli._pending_resume_sessions = None
    cli.session_id = "cli-session"
    cli.config = {"quick_commands": {}}
    received = []

    def handler(raw_args, context):
        received.append((raw_args, context))
        return "contextual-ok"

    with patch("cli._get_plugin_cmd_handler_names", return_value={"contextual"}), patch(
        "hermes_cli.plugins.get_plugin_command_handler", return_value=handler
    ):
        assert cli.process_command("/contextual Keep Case") is True

    assert "contextual-ok" in capsys.readouterr().out
    assert len(received) == 1
    raw_args, context = received[0]
    assert raw_args == "Keep Case"
    assert context.platform == "cli"
    assert context.session_id == "cli-session"
    assert context.source is None
    assert context.gateway_runner is None
