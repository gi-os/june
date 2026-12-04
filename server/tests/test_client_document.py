"""The project's shared client document is used only where it is served as JSON (issue 462).

GitHub's raw address answers ``text/plain`` and that can't be changed there. A service that checks the content type of a client
ID metadata document refuses every sign-in that names it, so June does not name it: she registers, as in 0.9. A document of the
owner's own (``client_metadata_url``) is theirs to serve, and is used as before.
"""

from urllib.parse import urlsplit

from helpers import ok
from june_server import connectors
from test_connector_depth import home, shared_document_served_as_json  # noqa: F401 (fixtures)
from test_connectors import ACME, OPEN_URL, acme, sign_in  # noqa: F401 (fixture)
from test_local_model import fake_model  # noqa: F401 (fixture)
from test_real_server import frozen, real_settings  # noqa: F401 (fixtures)


def test_a_service_that_takes_documents_still_gets_the_registration_while_the_shared_one_is_served_as_text(home, acme):
    acme.service.documents, acme.service.document_redirects = True, [connectors.SHARED_REDIRECT]
    sign_in(home, acme)
    assert len(acme.registered) == 1 and acme.registered[0]["redirect_uris"] == ["http://testserver/connectors/callback"]
    assert acme.service.document_clients == []  # June did not name an address the service would fetch as text


def test_the_shared_document_is_named_again_once_it_is_served_as_json(home, acme, shared_document_served_as_json):
    acme.service.documents, acme.service.document_redirects = True, [connectors.SHARED_REDIRECT]
    answer = ok(home.post(f"/v1/sources/{ACME}/connect", json={}), OPEN_URL)
    assert acme.registered == []
    acme.page(answer["url"])
    assert acme.service.document_clients == [connectors.SHARED_CLIENT_ID]


def test_the_flag_is_never_true_for_an_address_that_cannot_serve_json():
    """GitHub's raw host answers text/plain for every file: while the shared address is there, the flag stays false."""
    if urlsplit(connectors.SHARED_CLIENT_ID).hostname == "raw.githubusercontent.com":
        assert connectors.SHARED_CLIENT_SERVED_AS_JSON is False
