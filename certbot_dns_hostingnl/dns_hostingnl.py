"""DNS Authenticator for Hostingnl."""
import logging
from typing import Any
from typing import Callable
from typing import Dict
from typing import Iterable
from typing import List
from typing import Optional
import requests

from certbot import errors
from certbot.plugins import dns_common
from certbot.plugins.dns_common import CredentialsConfiguration

logger = logging.getLogger(__name__)

ACCOUNT_URL = 'https://mijn.hosting.nl/index.php?m=APIKeyGenerator'


def _hostingnl_zone_candidates(domain: str) -> Iterable[str]:
    """Yield plausible Hosting.nl zones, from most to least specific.

    Certbot supplies the requested identifier here, not necessarily the zone name.
    A two-label split fails for names below public suffixes such as ``co.uk`` and
    for Hosting.nl zones delegated below the registrable domain.  Start with
    Certbot's public-suffix-aware guesses when they are available, then retain
    any more-specific candidates so an explicitly managed sub-zone is not lost.
    """
    normalized_domain = domain.rstrip('.').lower()
    if not normalized_domain:
        return

    seen = set()

    def add(candidate: str) -> Iterable[str]:
        candidate = candidate.rstrip('.').lower()
        if candidate and candidate not in seen:
            seen.add(candidate)
            yield candidate

    # These include the registrable domain and stop at the public suffix on
    # supported Certbot versions. They are ordered from most to least specific.
    try:
        guesses = dns_common.base_domain_name_guesses(normalized_domain)
    except (AttributeError, ValueError):  # pragma: no cover - old Certbot fallback
        guesses = []

    for candidate in guesses:
        yield from add(candidate)

    # Older Certbot versions expose simple suffix guesses. Keep a local fallback
    # so the provider can still find a managed sub-zone, but do not use this to
    # determine a zone by itself: API lookup below decides which candidate exists.
    labels = normalized_domain.split('.')
    for index in range(len(labels)):
        yield from add('.'.join(labels[index:]))


class Authenticator(dns_common.DNSAuthenticator):
    """
    DNS Authenticator for Hostingnl
    This Authenticator uses the Hostingnl API to fulfill a dns-01 challenge.
    """

    description = """
    Obtain certificates using a DNS TXT record (if you are using Hostingnl for DNS).
    """
    ttl = 120

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.credentials: Optional[CredentialsConfiguration] = None
        self.record_id: Optional[str] = None
        self.zone: Optional[str] = None

    @classmethod
    def add_parser_arguments(
        cls,
        add: Callable[..., None],
        default_propagation_seconds: int = 10
    ) -> None:
        super().add_parser_arguments(add, default_propagation_seconds)
        add(
            "credentials",
            help="Hostingnl credentials INI file.",
            default="/etc/letsencrypt/hostingnl.ini",
        )

    def more_info(self) -> str:
        return """
        This plugin configures a DNS TXT record to respond
        to a dns-01 challenge using the Hostingnl API.
        """

    def _setup_credentials(self) -> None:
        self.credentials = self._configure_credentials(
            'credentials',
            'Hosting.nl credentials INI file',
            {
                "api_key": f"API key for Hosting.nl account, obtained from {ACCOUNT_URL}",
            },
        )

    def _perform(self, domain: str, validation_name: str, validation: str) -> None:
        client = self._get_hostingnl_client()
        self.zone = client.find_zone(domain)
        self.record_id = client.add_txt_record(
            self.zone,
            validation_name,
            validation,
            self.ttl,
        )

    def _cleanup(self, domain: str, validation_name: str, validation: str) -> None:
        if self.record_id:
            client = self._get_hostingnl_client()
            client.del_txt_record(self.zone or client.find_zone(domain), self.record_id)
        self.record_id = None
        self.zone = None

    def _get_hostingnl_client(self) -> "_HostingnlClient":
        if not self.credentials:  # pragma: no cover
            raise errors.Error("Plugin has not been prepared.")
        return _HostingnlClient(api_key = self.credentials.conf('api-key'))


class _HostingnlClient:
    """Encapsulates all communication with the Hosting.nl API."""

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.api_url = "https://api.hosting.nl"

    def find_zone(self, domain: str) -> str:
        """Return the most-specific domain candidate managed by Hosting.nl."""
        for candidate in _hostingnl_zone_candidates(domain):
            try:
                response = requests.get(
                    f"{self.api_url}/domains/{candidate}/dns",
                    headers={"API-TOKEN": self.api_key},
                )
                if response.status_code == 404:
                    continue
                response.raise_for_status()
                logger.debug("Found Hosting.nl zone %s for domain %s", candidate, domain)
                return candidate
            except requests.RequestException as error:
                logger.error("Error communicating with the Hosting.nl API: %s", error)
                raise errors.PluginError(
                    "Error communicating with the Hosting.nl API: {0}".format(error))

        raise errors.PluginError(
            "Unable to find a Hosting.nl DNS zone for {0}".format(domain))

    def add_txt_record(
        self,
        domain: str,
        record_name: str,
        record_content: str,
        record_ttl: int,
    ) -> str:
        """Add a TXT record using the supplied information."""
        data = [{
            'type': 'TXT',
            'name': record_name,
            'content': '"' + record_content + '"',
            'ttl': f"{record_ttl}",
            'prio': "0",
        }]

        try:
            logger.debug("Attempting to add record to domain %s", domain)
            response = requests.post(
                f"{self.api_url}/domains/{domain}/dns",
                headers={"API-TOKEN": self.api_key},
                json=data,
            )
            response.raise_for_status()
            logger.debug('Response: %s', response.json())
            record_id = response.json()["data"][0]["id"]
        except requests.RequestException as error:
            logger.error("Error communicating with the Hosting.nl API: %s", error)
            raise errors.PluginError(
                "Error communicating with the Hosting.nl API: {0}".format(error))

        logger.debug("Successfully added TXT record with record_id: %s", record_id)
        return record_id

    def del_txt_record(self, domain: str, record_id: str) -> None:
        """Delete a TXT record using the supplied information.

        Failures are logged, but not raised.
        """
        logger.debug("Attempting to delete record with record_id: %s", record_id)
        try:
            response = requests.delete(
                f"{self.api_url}/domains/{domain}/dns",
                headers={"API-TOKEN": self.api_key},
                json=[{"id": record_id}],
            )
            response.raise_for_status()
            logger.debug("Response: %s", response.json())
        except requests.RequestException as error:
            logger.debug("Encountered error deleting record: %s", error)
