"""What the panel modules share: the error that becomes an HTTP answer and the GitHub REST client."""
import http.client
from http import HTTPStatus
import io
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
import zipfile

from .http import NoRedirect, RequestError, json_request

GITHUB_API = "https://api.github.com"
MAX_ARTIFACT = 8_000_000
MAX_REPORT = 32_000_000
# GitHub answers an artifact download with a short-lived signed link on one of these hosts.
ARTIFACT_HOSTS = (".blob.core.windows.net", ".githubusercontent.com")


class PanelError(Exception):
    def __init__(self, message, status=HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


def _open(url, headers):
    """(status, Location, body) of one GET, without following redirects."""
    try:
        with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=30) as reply:
            return reply.status, None, reply.read(MAX_ARTIFACT + 1)
    except HTTPError as exc:
        location = exc.headers.get("Location")
        exc.close()
        return exc.code, location, b""
    except (URLError, OSError, ValueError, http.client.HTTPException):
        raise PanelError("Could not download the artifact from GitHub", HTTPStatus.BAD_GATEWAY) from None


class GitHubClient:
    def __init__(self, token, request=None, fetch=None):
        self.token = token
        self.request = request or json_request
        self.fetch = fetch or _open

    def headers(self):
        if not self.token:
            raise PanelError("The panel has no GitHub token", HTTPStatus.SERVICE_UNAVAILABLE)
        return {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                "Authorization": f"Bearer {self.token}", "User-Agent": "codemurphy-panel"}

    def call(self, path, method="GET", body=None):
        headers = self.headers()
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            return self.request(GITHUB_API + path, method=method, headers=headers, body=body, timeout=20,
                                limit=4_000_000)
        except RequestError as exc:
            if exc.status == 404:
                raise PanelError("Not found on GitHub (check the token's repository access)",
                                 HTTPStatus.NOT_FOUND) from None
            raise PanelError(f"GitHub {exc}", HTTPStatus.BAD_GATEWAY) from None

    def artifact_json(self, repo, artifact_id):
        """The single JSON file inside an Actions artifact. The token never follows the redirect."""
        bad = PanelError("The review artifact could not be read", HTTPStatus.BAD_GATEWAY)
        status, location, raw = self.fetch(f"{GITHUB_API}/repos/{repo}/actions/artifacts/{artifact_id}/zip",
                                           self.headers())
        if status in (301, 302, 303, 307, 308):
            parts = urlsplit(location or "")
            if parts.scheme != "https" or not (parts.hostname or "").endswith(ARTIFACT_HOSTS):
                raise bad
            status, _, raw = self.fetch(location, {"User-Agent": "codemurphy-panel"})
        if status != 200 or len(raw) > MAX_ARTIFACT:
            raise bad
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                [entry] = [x for x in archive.infolist() if x.filename.endswith(".json")]
                with archive.open(entry) as file:
                    data = file.read(MAX_REPORT + 1)
            if len(data) > MAX_REPORT:
                raise bad
            report = json.loads(data)
        except (ValueError, OSError, RuntimeError, NotImplementedError, zipfile.BadZipFile, RecursionError):
            raise bad from None
        if not isinstance(report, dict):
            raise bad
        return report
