"""Tests for Hosting.nl DNS zone selection."""
from unittest import mock

import pytest
import requests
from certbot import errors

from certbot_dns_hostingnl import dns_hostingnl
from certbot_dns_hostingnl.dns_hostingnl import _HostingnlClient
from certbot_dns_hostingnl.dns_hostingnl import _hostingnl_zone_candidates


def response(status_code):
    result = mock.Mock()
    result.status_code = status_code
    if status_code >= 400:
        result.raise_for_status.side_effect = requests.HTTPError("HTTP {0}".format(status_code))
    return result


def set_public_suffix_guesses(monkeypatch, guesses):
    monkeypatch.setattr(
        dns_hostingnl.dns_common,
        "base_domain_name_guesses",
        lambda domain: guesses,
    )


def test_zone_candidates_keep_most_specific_subdomains(monkeypatch):
    set_public_suffix_guesses(monkeypatch, ["example.co.uk", "co.uk"])

    candidates = list(_hostingnl_zone_candidates("_acme-challenge.api.example.co.uk."))

    assert candidates[:4] == [
        "example.co.uk",
        "co.uk",
        "_acme-challenge.api.example.co.uk",
        "api.example.co.uk",
    ]
    assert "example.co.uk" in candidates


def test_find_zone_uses_most_specific_managed_candidate(monkeypatch):
    set_public_suffix_guesses(monkeypatch, ["example.co.uk", "co.uk"])
    get = mock.Mock(side_effect=[response(404), response(404), response(404), response(200)])
    monkeypatch.setattr(dns_hostingnl.requests, "get", get)

    zone = _HostingnlClient("token").find_zone("_acme-challenge.api.example.co.uk")

    assert zone == "api.example.co.uk"
    assert [call.args[0] for call in get.call_args_list] == [
        "https://api.hosting.nl/domains/example.co.uk/dns",
        "https://api.hosting.nl/domains/co.uk/dns",
        "https://api.hosting.nl/domains/_acme-challenge.api.example.co.uk/dns",
        "https://api.hosting.nl/domains/api.example.co.uk/dns",
    ]


def test_find_zone_stops_at_first_matching_candidate(monkeypatch):
    set_public_suffix_guesses(monkeypatch, ["example.co.uk", "co.uk"])
    get = mock.Mock(side_effect=[response(200)])
    monkeypatch.setattr(dns_hostingnl.requests, "get", get)

    assert _HostingnlClient("token").find_zone("www.example.co.uk") == "example.co.uk"
    assert get.call_count == 1


def test_find_zone_raises_when_no_candidate_is_managed(monkeypatch):
    set_public_suffix_guesses(monkeypatch, ["example.com", "com"])
    monkeypatch.setattr(
        dns_hostingnl.requests,
        "get",
        mock.Mock(return_value=response(404)),
    )

    with pytest.raises(errors.PluginError, match="Unable to find a Hosting.nl DNS zone"):
        _HostingnlClient("token").find_zone("www.example.com")


def test_find_zone_wraps_api_errors(monkeypatch):
    set_public_suffix_guesses(monkeypatch, ["example.com"])
    monkeypatch.setattr(
        dns_hostingnl.requests,
        "get",
        mock.Mock(side_effect=requests.ConnectionError("offline")),
    )

    with pytest.raises(errors.PluginError, match="offline"):
        _HostingnlClient("token").find_zone("www.example.com")
