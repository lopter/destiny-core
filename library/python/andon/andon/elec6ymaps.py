# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Read the carbon intensity of a zone from Electricity Maps.

Only the standard library is used: urllib.request does the HTTP and ssl
builds the TLS context. See Client.__init__ for what validates the
server certificate.

The free API tier is tied to one zone, picked when the token is created,
and allows about 50 requests per hour. The zone series is revised
continuously: a refresh pass rewrites points across the whole 24 hour
window every 11 to 44 minutes, so polling faster than every 10 minutes
returns the same value and only spends quota.
"""

import json
import logging
import ssl
import time
import typing
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger("andon.elec6ymaps")

API_BASE = "https://api.electricitymaps.com/v4"
CAISO_ZONE = "US-CAL-CISO"

# The API serves 5_minutes, 15_minutes and hourly. CAISO has real
# 5 minute points: /carbon-intensity/history returns 288 of them for a
# 24 hour window, none of them flagged as estimated.
TEMPORAL_GRANULARITY = "5_minutes"

# The API takes direct or lifecycle and documents no default, so
# always send it.
EMISSION_FACTOR_TYPE = "lifecycle"

TIMEOUT_S = 30.0

ATTEMPTS = 3
BACKOFF_S = 5.0

Payload = dict[str, typing.Any]


class Error(Exception):
    """Electricity Maps did not return a usable carbon intensity."""


def get_latest_caiso_carbon_intensity(
    electricity_maps_api_token: str,
) -> int:
    """Return the latest CAISO carbon intensity in gCO2eq/kWh.

    Raises Error when every attempt fails.
    """
    client = Client(api_token=electricity_maps_api_token)
    return client.carbon_intensity()


class Client:
    """Read the carbon intensity of one zone."""

    def __init__(
        self,
        api_token: str,
        zone: str = CAISO_ZONE,
        temporal_granularity: str = TEMPORAL_GRANULARITY,
        emission_factor_type: str = EMISSION_FACTOR_TYPE,
        attempts: int = ATTEMPTS,
        backoff_s: float = BACKOFF_S,
    ) -> None:
        self._api_token = api_token
        self._zone = zone
        self._temporal_granularity = temporal_granularity
        self._emission_factor_type = emission_factor_type
        self._attempts = attempts
        self._backoff_s = backoff_s
        # ssl.create_default_context() is what makes the request safe:
        # it sets check_hostname = True and verify_mode = CERT_REQUIRED,
        # and calls load_default_certs() to read the system trust store.
        # OpenSSL then does the chain and hostname checks during the
        # handshake. Build it once per client: parsing the trust store
        # costs ~172 certificates on a NixOS host and does not change
        # between requests.
        self._ssl_context = ssl.create_default_context()

    def carbon_intensity(self) -> int:
        """gCO2eq/kWh for the most recent interval of self._zone.

        Tries self._attempts times, then raises Error listing every
        failure.
        """
        failures: list[str] = []
        for attempt in range(1, self._attempts + 1):
            try:
                payload = self._get(path="carbon-intensity/latest")
                return self._parse_carbon_intensity(payload=payload)
            except Error as error:
                failures.append(f"attempt {attempt}: {error}")
                logger.warning(
                    f"{self._zone}: attempt {attempt} of "
                    f"{self._attempts} failed: {error}"
                )
            if attempt < self._attempts:
                # Dumb backoff: a fixed step per attempt, no jitter and
                # no cap. With the defaults that waits 5s then 10s, so
                # the caller blocks for at most 15s before Error.
                delay_s = self._backoff_s * attempt
                logger.info(f"{self._zone}: retrying in {delay_s:g}s")
                time.sleep(delay_s)
        reasons = "; ".join(failures)
        raise Error(
            f"Could not read the carbon intensity of {self._zone} "
            f"after {self._attempts} attempts: {reasons}"
        )

    def _get(self, path: str) -> Payload:
        query = urllib.parse.urlencode(
            query={
                "zone": self._zone,
                "temporalGranularity": self._temporal_granularity,
                "emissionFactorType": self._emission_factor_type,
            },
        )
        url = f"{API_BASE}/{path}?{query}"
        request = urllib.request.Request(
            url=url,
            headers={"auth-token": self._api_token},
            method="GET",
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=TIMEOUT_S,
                context=self._ssl_context,
            ) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            # The API explains refusals in the body, for example an
            # invalid token or a zone the token is not entitled to.
            detail = error.read().decode(
                encoding="utf-8",
                errors="replace",
            )
            raise Error(
                f"GET {url} returned HTTP {error.code} "
                f"({error.reason}): {detail}"
            ) from error
        except (urllib.error.URLError, TimeoutError) as error:
            # A certificate that does not validate arrives here, as a
            # URLError wrapping ssl.SSLCertVerificationError.
            raise Error(f"GET {url} failed: {error}") from error
        try:
            payload = json.loads(s=body)
        except json.JSONDecodeError as error:
            raise Error(
                f"GET {url} returned a body that is not JSON "
                f"({error}): {body[:200]!r}"
            ) from error
        if not isinstance(payload, dict):
            raise Error(
                f"GET {url} returned a JSON "
                f"{type(payload).__name__}, expected an object"
            )
        return payload

    def _parse_carbon_intensity(self, payload: Payload) -> int:
        value = payload.get("carbonIntensity")
        # bool is a subclass of int, so reject it explicitly.
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise Error(
                f"{self._zone}: carbonIntensity is {value!r}, "
                f"expected a number; the payload holds "
                f"{sorted(payload)}"
            )
        logger.info(
            f"{self._zone}: {value}gCO2eq/kWh for "
            f"{payload.get('datetime')}, granularity "
            f"{payload.get('temporalGranularity')}, emission factor "
            f"{payload.get('emissionFactorType')}, updated at "
            f"{payload.get('updatedAt')}, estimated "
            f"{payload.get('isEstimated')}"
        )
        return round(value)
