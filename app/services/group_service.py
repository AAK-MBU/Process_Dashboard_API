"""Brugerens principaler: az-identet og de sikkerhedsgrupper, brugeren er medlem af.

Grupperne slås op i gruppeopslaget ved login (``POST /api/v2/me/login``) og gælder, til
brugeren logger ind igen. Som sikkerhedsnet udløber de desuden hver nat på klokkeslættet
i ``GROUP_CACHE_DAILY_EXPIRY`` (dansk tid), ligesom BFF'ens sessionscookie. Findes der
ingen gyldige grupper, når et kald kommer, slås de op med det samme.

Fejler opslaget, fejler tjekket lukket: brugeren får ingen grupper, og kun adgang givet
direkte til az-identet gælder. Fejlen logges, og intet gemmes, så næste kald prøver igen.

Principalerne huskes i databasesessionens ``info``, så ét API-kald højst slår op én gang.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.core.config import settings
from app.integrations.group_directory import GroupDirectoryError, get_group_directory
from app.models import UserGroupCache, normalize_group_key
from app.models.access import json_list

logger = logging.getLogger(__name__)

_LOCAL_TZ = ZoneInfo("Europe/Copenhagen")
_MEMO_KEY = "v2_user_principals"


@dataclass(frozen=True)
class UserPrincipals:
    """En brugers principaler: az-identet og gruppenøglerne (sorteret)."""

    az_ident: str
    groups: tuple[str, ...]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def last_daily_expiry(now: datetime | None = None) -> datetime:
    """Seneste natlige udløb før ``now`` som naiv UTC.

    Args:
        now: Tidspunkt som naiv UTC. Standard er nu.
    """
    now_utc = (now or _now()).replace(tzinfo=UTC)
    local = now_utc.astimezone(_LOCAL_TZ)
    hour, minute = (int(part) for part in settings.GROUP_CACHE_DAILY_EXPIRY.split(":"))
    expiry = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if expiry > local:
        expiry = (local - timedelta(days=1)).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
    return expiry.astimezone(UTC).replace(tzinfo=None)


class GroupService:
    """Opslag og cache af brugerens sikkerhedsgrupper."""

    def __init__(self, db: Session):
        self.db = db

    def _memo(self) -> dict[str, UserPrincipals]:
        return self.db.info.setdefault(_MEMO_KEY, {})

    def principals(self, az_ident: str) -> UserPrincipals:
        """Brugerens principaler fra cachen, eller fra et nyt opslag, hvis den er udløbet."""
        memo = self._memo()
        if az_ident in memo:
            return memo[az_ident]
        row = self.db.get(UserGroupCache, az_ident)
        if row is not None and row.fetched_at > last_daily_expiry():
            groups = tuple(sorted(json_list(row.groups)))
        else:
            groups, _ = self._lookup_and_store(az_ident)
        result = UserPrincipals(az_ident, groups)
        memo[az_ident] = result
        return result

    def login(self, az_ident: str) -> tuple[UserPrincipals, bool]:
        """Slå brugerens grupper op igen og gem dem til næste login.

        Returns:
            Principalerne og om opslaget fejlede (så har brugeren ingen grupper).
        """
        groups, failed = self._lookup_and_store(az_ident)
        result = UserPrincipals(az_ident, groups)
        self._memo()[az_ident] = result
        return result, failed

    def _lookup_and_store(self, az_ident: str) -> tuple[tuple[str, ...], bool]:
        """Opslag i gruppeopslaget. Gemmer resultatet; ved fejl fjernes gemte grupper."""
        try:
            groups = tuple(
                sorted(
                    {
                        normalize_group_key(g)
                        for g in get_group_directory(self.db).get_groups(az_ident)
                    }
                )
            )
        except (GroupDirectoryError, ValueError) as e:
            logger.warning("Group lookup failed for a user; no group access this call: %s", e)
            row = self.db.get(UserGroupCache, az_ident)
            if row is not None:
                self.db.delete(row)
                self.db.commit()
            return (), True
        row = self.db.get(UserGroupCache, az_ident)
        if row is None:
            row = UserGroupCache(az_ident=az_ident, groups=list(groups), fetched_at=_now())
        else:
            row.groups = list(groups)
            row.fetched_at = _now()
        self.db.add(row)
        try:
            self.db.commit()
        except IntegrityError:
            # En samtidig forespørgsel nåede at gemme brugerens grupper.
            self.db.rollback()
        return groups, False
