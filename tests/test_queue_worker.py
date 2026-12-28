from unittest.mock import Mock

from api.queue_worker import handler
from music_links_bot.tg.bot_actions import action_spec


def test_retired_worker_never_delivers():
    for call in (handler.do_GET, handler.do_POST):
        response = Mock()
        call(response)
        response.send_response.assert_called_once_with(410)
        response.end_headers.assert_called_once_with()
    assert action_spec("queue", "retry_confirm") is None
