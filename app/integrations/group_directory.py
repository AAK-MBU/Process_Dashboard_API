"""Opslag af en brugers sikkerhedsgrupper (az-ident → gruppenøgler).

Grupperne slås op i SBSYS (``SbsysGroupDirectory`` i ``app.integrations.sbsys``), så
gruppenøglerne er de samme som dem, der står på sagens sikkerhedssæt. API'et gemmer ikke
medlemskab af grupperne, kun brugerens egne grupper fra seneste opslag
(``user_group_cache``).

``GROUP_DIRECTORY_CLIENT`` vælger opslaget: ``sbsys`` eller ``testdata``, der svarer fra
``mock_security_group_member`` (``TestDataGroupDirectory``).
"""

from abc import ABC, abstractmethod

from sqlmodel import Session, select

from app.core.config import settings
from app.models import MockSecurityGroupMember, normalize_group_key


class GroupDirectoryError(Exception):
    """Gruppeopslaget svarede ikke eller svarede med en fejl."""


class GroupDirectory(ABC):
    """Opslag af en brugers sikkerhedsgrupper."""

    @abstractmethod
    def get_groups(self, az_ident: str) -> list[str]:
        """Gruppenøgler for az-identet (små bogstaver). Raises GroupDirectoryError."""


class TestDataGroupDirectory(GroupDirectory):
    """Gruppeopslag, der læser testdata fra ``mock_security_group_member``."""

    __test__ = False  # ikke en pytest-klasse

    def __init__(self, db: Session):
        self.db = db

    def get_groups(self, az_ident: str) -> list[str]:
        rows = self.db.exec(
            select(MockSecurityGroupMember.group_key).where(
                MockSecurityGroupMember.az_ident == az_ident
            )
        ).all()
        return sorted({normalize_group_key(key) for key in rows})


def get_group_directory(db: Session) -> GroupDirectory:
    """Gruppeopslaget valgt med ``GROUP_DIRECTORY_CLIENT``.

    Raises:
        GroupDirectoryError: Ved en ukendt klient
    """
    if settings.GROUP_DIRECTORY_CLIENT == "testdata":
        return TestDataGroupDirectory(db)
    if settings.GROUP_DIRECTORY_CLIENT == "sbsys":
        from app.integrations.sbsys import SbsysGroupDirectory

        try:
            return SbsysGroupDirectory()
        except Exception as e:  # ufuldstændig SBSYS-opsætning
            raise GroupDirectoryError(f"SBSYS client not configured: {type(e).__name__}") from e
    raise GroupDirectoryError(f"Unknown GROUP_DIRECTORY_CLIENT '{settings.GROUP_DIRECTORY_CLIENT}'")
