"""Keeps mapping exports exactly as uploaded, with numbered versions per mapping.

A file is stored once per tenant however often it is uploaded. It is compressed and encrypted, and its
SHA-256 is checked again every time it is read, so what comes out is byte for byte what went in."""

from __future__ import annotations

import hashlib
import re
import uuid
import xml.etree.ElementTree as ET
import zlib
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..config import get_settings
from ..mapping.powercenter_xml import MappingParseError, inspect_export
from ..models import MappingAsset, MappingFile, MappingVersion
from ..security import crypto

MAX_EXPORT_BYTES = 20 * 1024 * 1024
MAX_MAPPINGS_PER_EXPORT = 200


class NotStored(Exception):
    """The export is fine but cannot be kept (no encryption key, or no space left)."""


class Damaged(Exception):
    """The stored bytes do not match their SHA-256."""


def clean_filename(name: str | None) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    return "".join(c for c in base if c.isprintable())[-300:] or "mapping.xml"


def _file(db: Session, tenant_id: uuid.UUID, data: bytes, filename: str | None, user_id: uuid.UUID | None) -> MappingFile:
    sha = hashlib.sha256(data).hexdigest()
    find = select(MappingFile).where(MappingFile.tenant_id == tenant_id, MappingFile.sha256 == sha)
    if (row := db.scalar(find)) is not None:
        return row
    try:
        content = crypto.encrypt_bytes(zlib.compress(data, 6))
    except crypto.EncryptionUnavailable as exc:
        raise NotStored("Mapping exports are stored encrypted, which needs CROSSSIGHT_ENCRYPTION_KEY on the API service.") from exc
    limit = get_settings().mapping_storage_mb_per_tenant * 1024 * 1024
    used = storage_used(db, tenant_id)
    if used + len(content) > limit:
        raise NotStored(f"No space left for mapping exports: {used / 1048576:.1f} of {limit // 1048576} MB used. "
                        "An administrator can raise CROSSSIGHT_MAPPING_STORAGE_MB_PER_TENANT.")
    db.execute(insert(MappingFile).values(
        id=uuid.uuid4(), tenant_id=tenant_id, sha256=sha, size_bytes=len(data), filename=clean_filename(filename),
        content=content, stored_bytes=len(content), created_by_user_id=user_id,
    ).on_conflict_do_nothing(constraint="uq_mapping_files_tenant_sha256"))
    return db.scalars(find).one()


def store(db: Session, tenant_id: uuid.UUID, data: bytes, root: ET.Element, *, filename: str | None,
          user_id: uuid.UUID | None, user_email: str | None) -> list[dict[str, Any]]:
    """Store the export and give every mapping in it a version, in the caller's transaction. Uploading
    the same file again adds nothing. Returns {"asset", "version", "created"} per mapping."""
    mappings = inspect_export(root)
    if not mappings:
        raise MappingParseError("The export contains no mapping. Export the mapping (or its workflow) with dependencies.")
    if len(mappings) > MAX_MAPPINGS_PER_EXPORT:
        raise MappingParseError(f"The export contains {len(mappings)} mappings; the limit is {MAX_MAPPINGS_PER_EXPORT}. Export fewer at a time.")
    names = [(m["repository"], m["folder"], m["name"]) for m in mappings]
    if any(not n[2].strip() or max(map(len, n)) > 300 for n in names):
        raise MappingParseError("A mapping in the export has no name, or a name longer than 300 characters.")
    if len(set(names)) != len(names):
        raise MappingParseError("The export contains the same mapping twice, so it is unclear which one is meant.")

    file = _file(db, tenant_id, data, filename, user_id)
    out = []
    # A fixed order, so two uploads at the same time cannot wait for each other.
    for m in sorted(mappings, key=lambda m: (m["repository"], m["folder"], m["name"])):
        key = dict(tenant_id=tenant_id, platform="powercenter", repository=m["repository"], folder=m["folder"], name=m["name"])
        db.execute(insert(MappingAsset).values(id=uuid.uuid4(), created_by_user_id=user_id, **key)
                   .on_conflict_do_nothing(constraint="uq_mapping_assets_identity"))
        asset = db.scalars(select(MappingAsset).filter_by(**key).with_for_update()).one()
        version = db.scalar(select(MappingVersion).where(MappingVersion.asset_id == asset.id, MappingVersion.file_id == file.id))
        created = version is None
        if version is None:
            last = db.scalar(select(func.max(MappingVersion.version_no)).where(MappingVersion.asset_id == asset.id)) or 0
            version = MappingVersion(tenant_id=tenant_id, asset_id=asset.id, file_id=file.id, version_no=last + 1,
                                     origin="original", details=m["details"], created_by_user_id=user_id, created_by_email=user_email)
            db.add(version)
            db.flush()
        out.append({"asset": asset, "version": version, "created": created})
    return out


def store_proposed(db: Session, base: MappingVersion, data: bytes, *, filename: str, repair_id: uuid.UUID, user_id: uuid.UUID | None,
                   user_email: str | None) -> MappingVersion:
    """Keep a repaired copy of `base` as a new version, in the caller's transaction."""
    file = _file(db, base.tenant_id, data, filename, user_id)
    db.scalars(select(MappingAsset).where(MappingAsset.id == base.asset_id).with_for_update()).one()
    found = db.scalar(select(MappingVersion).where(MappingVersion.asset_id == base.asset_id, MappingVersion.file_id == file.id))
    if found is not None:
        return found
    last = db.scalar(select(func.max(MappingVersion.version_no)).where(MappingVersion.asset_id == base.asset_id)) or 0
    # PowerCenter's own "valid" mark was given to the original, not to this copy.
    details = {**base.details, "marked_valid": None, "repair_id": str(repair_id), "based_on": base.version_no}
    version = MappingVersion(tenant_id=base.tenant_id, asset_id=base.asset_id, file_id=file.id, version_no=last + 1, origin="proposed", details=details,
                             created_by_user_id=user_id, created_by_email=user_email)
    db.add(version)
    db.flush()
    return version


def read_original(file: MappingFile) -> bytes:
    """The uploaded bytes, verified against the stored SHA-256."""
    try:
        data = zlib.decompress(crypto.decrypt_bytes(file.content))
    except zlib.error as exc:
        raise Damaged from exc
    if len(data) != file.size_bytes or hashlib.sha256(data).hexdigest() != file.sha256:
        raise Damaged
    return data


def storage_used(db: Session, tenant_id: uuid.UUID) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(MappingFile.stored_bytes), 0)).where(MappingFile.tenant_id == tenant_id)) or 0)
