#
# SPDX-FileCopyrightText: Dumpyara Project
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""Android build property parsing and device information extraction."""

from dataclasses import dataclass, field
from pathlib import Path
from re import compile as re_compile
from typing import Dict, List, Optional, Sequence, Tuple

# Property files are plain text, but OEMs occasionally ship them with stray
# binary padding, so decoding is done leniently.
_PROP_ENCODING = "UTF-8"

# Values vendors leave in place of a real identity. MediaTek reference firmware
# in particular ships "Unknown" and "alps" for the device and manufacturer, and
# taking them at face value hides the properties that do identify the device.
# Matching is exact, so a genuine value such as "generic_x86-user" is kept.
PLACEHOLDER_VALUES = frozenset(
    {
        "unknown",
        "alps",
        "generic",
        "oem",
        "none",
        "null",
        "default",
        "undefined",
    }
)

_INVALID_REF_CHARS = re_compile(r"[^A-Za-z0-9._-]+")
_INVALID_TOPIC_CHARS = re_compile(r"[^a-z0-9-]+")

# GitHub rejects topics longer than this, and allows at most 20 of them.
MAX_TOPIC_LENGTH = 35
MAX_TOPICS = 20


def is_placeholder(value: str) -> bool:
    """Return whether a property value stands in for a real one."""
    return value.strip().lower() in PLACEHOLDER_VALUES


def parse_prop_file(path: Path) -> Dict[str, str]:
    """Parse a build.prop-style file into a key/value mapping.

    The first occurrence of a key wins, matching how Android itself resolves
    duplicated properties within a single file.
    """
    props: Dict[str, str] = {}

    try:
        content = path.read_text(encoding=_PROP_ENCODING, errors="ignore")
    except OSError:
        return props

    for line in content.splitlines():
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        key, separator, value = line.partition("=")
        if not separator:
            continue

        props.setdefault(key.strip(), value.strip())

    return props


class PropStore:
    """Lazily parses the property files of an extracted dump."""

    # Globs used when a property may live in any property file of the dump.
    _WILDCARD_PATTERNS = (
        "*/build*.prop",
        "*/etc/build*.prop",
        "*/*/build*.prop",
        "*/*/etc/build*.prop",
        "*/euclid/*/build*.prop",
    )

    def __init__(self, path: Path):
        self.path = path
        self._cache: Dict[Path, Dict[str, str]] = {}
        self._wildcard_files: Optional[List[Path]] = None

    def props(self, file: Path) -> Dict[str, str]:
        """Return the parsed properties of a single file."""
        if file not in self._cache:
            self._cache[file] = parse_prop_file(file)

        return self._cache[file]

    def _expand(self, pattern: str) -> List[Path]:
        """Expand a glob relative to the dump root, in a stable order."""
        return sorted(file for file in self.path.glob(pattern) if file.is_file())

    def find(
        self, prop: str, patterns: Sequence[str], skip_placeholders: bool = True
    ) -> Optional[str]:
        """Return the first value of ``prop`` across ``patterns``, in order.

        Placeholder values are skipped by default so that resolution continues
        to a property that actually identifies the device.
        """
        for pattern in patterns:
            for file in self._expand(pattern):
                value = self.props(file).get(prop)
                if value and not (skip_placeholders and is_placeholder(value)):
                    return value

        return None

    def find_chain(
        self, chain: Sequence[Tuple[str, Sequence[str]]], skip_placeholders: bool = True
    ) -> Optional[str]:
        """Walk a list of (property, patterns) candidates until one resolves."""
        for prop, patterns in chain:
            value = self.find(prop, patterns, skip_placeholders)
            if value:
                return value

        return None

    def find_anywhere(self, prop: str) -> Optional[str]:
        """Return the value of ``prop`` from any property file in the dump."""
        if self._wildcard_files is None:
            files: List[Path] = []
            for pattern in self._WILDCARD_PATTERNS:
                files.extend(self._expand(pattern))

            # Preserve order while dropping duplicates produced by overlapping globs.
            self._wildcard_files = list(dict.fromkeys(files))

        for file in self._wildcard_files:
            value = self.props(file).get(prop)
            if value:
                return value

        return None


# Property files searched for the bulk of the device properties, in the order
# the upstream shell implementation consults them.
_SYSTEM = ("system/build.prop", "system/system/build.prop")
_SYSTEM_ANY = ("system/build*.prop", "system/system/build*.prop")
_VENDOR_SYSTEM = ("vendor/build.prop",) + _SYSTEM
_VENDOR_SYSTEM_ANY = ("vendor/build*.prop",) + _SYSTEM_ANY

_FLAVOR_CHAIN = (
    ("ro.build.flavor", _VENDOR_SYSTEM),
    ("ro.vendor.build.flavor", ("vendor/build*.prop",)),
    ("ro.build.flavor", _VENDOR_SYSTEM_ANY),
    ("ro.system.build.flavor", _SYSTEM_ANY),
    ("ro.build.type", _SYSTEM_ANY),
)

_RELEASE_CHAIN = (
    ("ro.build.version.release", ("my_manifest/build*.prop",) + _VENDOR_SYSTEM_ANY),
    ("ro.vendor.build.version.release", ("vendor/build*.prop",)),
    ("ro.system.build.version.release", _SYSTEM_ANY),
)

_ID_CHAIN = (
    ("ro.build.id", ("my_manifest/build*.prop",)),
    ("ro.build.id", ("system/system/build_default.prop",)),
    ("ro.build.id", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.build.id", _VENDOR_SYSTEM_ANY),
    ("ro.vendor.build.id", ("vendor/build*.prop",)),
    ("ro.system.build.id", _SYSTEM_ANY),
)

_INCREMENTAL_CHAIN = (
    ("ro.build.version.incremental", ("my_manifest/build*.prop",)),
    ("ro.build.version.incremental", ("system/system/build_default.prop",)),
    ("ro.build.version.incremental", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.build.version.incremental", _VENDOR_SYSTEM_ANY),
    ("ro.vendor.build.version.incremental", ("my_manifest/build*.prop",)),
    ("ro.vendor.build.version.incremental", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.vendor.build.version.incremental", ("vendor/build*.prop",)),
    ("ro.system.build.version.incremental", _SYSTEM_ANY),
    ("ro.build.version.incremental", ("my_product/build*.prop",)),
    ("ro.system.build.version.incremental", ("my_product/build*.prop",)),
    ("ro.vendor.build.version.incremental", ("my_product/build*.prop",)),
)

_TAGS_CHAIN = (
    ("ro.build.tags", _VENDOR_SYSTEM_ANY),
    ("ro.vendor.build.tags", ("vendor/build*.prop",)),
    ("ro.system.build.tags", _SYSTEM_ANY),
)

_PLATFORM_CHAIN = (
    ("ro.board.platform", _VENDOR_SYSTEM_ANY),
    ("ro.vendor.board.platform", ("vendor/build*.prop",)),
    ("ro.system.board.platform", _SYSTEM_ANY),
)

_MANUFACTURER_CHAIN = (
    ("ro.product.odm.manufacturer", ("odm/etc/build*.prop",)),
    ("ro.product.manufacturer", ("odm/etc/fingerprint/build.default.prop",)),
    ("ro.product.manufacturer", ("my_product/build*.prop",)),
    ("ro.product.manufacturer", ("my_manifest/build*.prop",)),
    ("ro.product.manufacturer", ("system/system/build_default.prop",)),
    ("ro.product.manufacturer", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.product.manufacturer", _VENDOR_SYSTEM_ANY),
    ("ro.product.brand.sub", ("my_product/build*.prop",)),
    ("ro.product.brand.sub", ("system/system/euclid/my_product/build*.prop",)),
    ("ro.vendor.product.manufacturer", ("vendor/build*.prop",)),
    ("ro.product.vendor.manufacturer", ("my_manifest/build*.prop",)),
    ("ro.product.vendor.manufacturer", ("system/system/build_default.prop",)),
    ("ro.product.vendor.manufacturer", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.product.vendor.manufacturer", ("vendor/build*.prop",)),
    ("ro.system.product.manufacturer", _SYSTEM_ANY),
    ("ro.product.system.manufacturer", _SYSTEM_ANY),
    ("ro.product.odm.manufacturer", ("my_manifest/build*.prop",)),
    ("ro.product.odm.manufacturer", ("system/system/build_default.prop",)),
    ("ro.product.odm.manufacturer", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.product.odm.manufacturer", ("vendor/odm/etc/build*.prop",)),
    ("ro.product.manufacturer", ("oppo_product/build*.prop", "my_product/build*.prop")),
    ("ro.product.manufacturer", ("vendor/euclid/*/build.prop",)),
    ("ro.system.product.manufacturer", ("vendor/euclid/*/build.prop",)),
    ("ro.product.product.manufacturer", ("vendor/euclid/product/build*.prop",)),
)

_FINGERPRINT_CHAIN = (
    ("ro.odm.build.fingerprint", ("odm/etc/*build*.prop",)),
    ("ro.vendor.build.fingerprint", ("my_manifest/build*.prop",)),
    ("ro.vendor.build.fingerprint", ("system/system/build_default.prop",)),
    ("ro.vendor.build.fingerprint", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.vendor.build.fingerprint", ("odm/etc/fingerprint/build.default.prop",)),
    ("ro.vendor.build.fingerprint", ("vendor/build*.prop",)),
    ("ro.build.fingerprint", ("my_manifest/build*.prop",)),
    ("ro.build.fingerprint", ("system/system/build_default.prop",)),
    ("ro.build.fingerprint", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.build.fingerprint", _SYSTEM_ANY),
    ("ro.product.build.fingerprint", ("product/build*.prop",)),
    ("ro.system.build.fingerprint", _SYSTEM_ANY),
    ("ro.build.fingerprint", ("my_product/build.prop",)),
    ("ro.system.build.fingerprint", ("my_product/build.prop",)),
    ("ro.vendor.build.fingerprint", ("my_product/build.prop",)),
)

_CODENAME_CHAIN = (
    ("ro.product.odm.device", ("odm/etc/build*.prop",)),
    ("ro.product.odm.device", ("system/system/build_default.prop",)),
    ("ro.product.device", ("odm/etc/fingerprint/build.default.prop",)),
    ("ro.product.device", ("my_manifest/build*.prop",)),
    ("ro.product.device", ("system/system/build_default.prop",)),
    ("ro.product.device", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.product.vendor.device", ("system/system/build_default.prop",)),
    ("ro.product.vendor.device", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.vendor.product.device", ("system/system/build_default.prop",)),
    ("ro.vendor.product.device", ("vendor/build*.prop",)),
    ("ro.product.vendor.device", ("vendor/build*.prop",)),
    ("ro.product.device", _VENDOR_SYSTEM_ANY),
    ("ro.vendor.product.device.oem", ("odm/build.prop",)),
    ("ro.vendor.product.device.oem", ("vendor/euclid/odm/build.prop",)),
    ("ro.product.vendor.device", ("my_manifest/build*.prop",)),
    ("ro.product.system.device", _SYSTEM_ANY),
    ("ro.product.system.device", ("vendor/euclid/*/build.prop",)),
    ("ro.product.product.device", ("vendor/euclid/*/build.prop",)),
    ("ro.product.product.device", ("system/system/build_default.prop",)),
    ("ro.product.product.model", ("vendor/euclid/*/build.prop",)),
    ("ro.product.device", ("oppo_product/build*.prop", "my_product/build*.prop")),
    ("ro.product.product.device", ("oppo_product/build*.prop",)),
    ("ro.product.system.device", ("my_product/build*.prop",)),
    ("ro.product.vendor.device", ("my_product/build*.prop",)),
)

_BRAND_CHAIN = (
    ("ro.product.odm.brand", ("odm/etc/build*.prop",)),
    ("ro.product.odm.brand", ("system/system/build_default.prop",)),
    ("ro.product.brand", ("odm/etc/fingerprint/build.default.prop",)),
    ("ro.product.brand", ("my_product/build*.prop",)),
    ("ro.product.brand", ("system/system/build_default.prop",)),
    ("ro.product.brand", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.product.brand", _VENDOR_SYSTEM_ANY),
    ("ro.product.brand.sub", ("my_product/build*.prop",)),
    ("ro.product.brand.sub", ("system/system/euclid/my_product/build*.prop",)),
    ("ro.product.vendor.brand", ("my_manifest/build*.prop",)),
    ("ro.product.vendor.brand", ("system/system/build_default.prop",)),
    ("ro.product.vendor.brand", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.product.vendor.brand", ("vendor/build*.prop",)),
    ("ro.vendor.product.brand", ("vendor/build*.prop",)),
    ("ro.product.system.brand", _SYSTEM_ANY),
)

# Consulted after the main brand chain, mirroring upstream's OPPO special case.
_BRAND_EUCLID_CHAIN = (
    ("ro.product.system.brand", ("vendor/euclid/*/build.prop",)),
    ("ro.product.product.brand", ("vendor/euclid/product/build*.prop",)),
    ("ro.product.odm.brand", ("my_manifest/build*.prop",)),
    ("ro.product.odm.brand", ("vendor/euclid/my_manifest/build.prop",)),
    ("ro.product.odm.brand", ("vendor/odm/etc/build*.prop",)),
    ("ro.product.brand", ("oppo_product/build*.prop", "my_product/build*.prop")),
)

_DESCRIPTION_CHAIN = (
    ("ro.build.description", _SYSTEM),
    ("ro.build.description", _SYSTEM_ANY),
    ("ro.vendor.build.description", ("vendor/build.prop",)),
    ("ro.vendor.build.description", ("vendor/build*.prop",)),
    ("ro.product.build.description", ("product/build.prop",)),
    ("ro.product.build.description", ("product/build*.prop",)),
    ("ro.system.build.description", _SYSTEM_ANY),
)

_AB_CHAIN = (("ro.build.ab_update", _VENDOR_SYSTEM_ANY),)

# Vendors ship property files such as vendor/pro.build.prop, so the name is
# matched loosely rather than anchored to a "build" prefix.
_ANY_ODM = ("odm/etc/*build*.prop", "vendor/odm/etc/*build*.prop")
_ANY_VENDOR = ("vendor/*build*.prop",)
_ANY_PRODUCT = ("product/*build*.prop", "product/etc/*build*.prop")

# Android 10 split the product properties per partition. The odm and vendor
# copies name the actual device, while the system copy of a GSI-style build
# carries something generic like "qssi system image for arm64", so it is
# consulted only once the device-specific ones are exhausted.
_MODEL_CHAIN = (
    ("ro.product.model", _VENDOR_SYSTEM_ANY),
    ("ro.product.odm.model", _ANY_ODM + _ANY_VENDOR),
    ("ro.product.vendor.model", _ANY_VENDOR),
    ("ro.product.product.model", _ANY_PRODUCT),
    ("ro.product.system_ext.model", ("system_ext/*build*.prop",)),
    ("ro.product.system.model", _SYSTEM_ANY),
)

# Version properties that uniquely identify an AOSP-derived custom ROM.
CUSTOM_ROM_PROPS: Tuple[Tuple[str, str], ...] = (
    ("ro.lineage.version", "LineageOS"),
    ("ro.lineage.build.version", "LineageOS"),
    ("ro.lmodroid.version", "LMODroid"),
    ("ro.aospa.version", "Paranoid Android"),
    ("ro.pa.version", "Paranoid Android"),
    ("ro.crdroid.version", "crDroid"),
    ("ro.crdroid.display.version", "crDroid"),
    ("ro.rr.version", "Resurrection Remix"),
    ("ro.aicp.version", "AICP"),
    ("ro.omni.version", "OmniROM"),
    ("ro.evolution.version", "Evolution X"),
    ("ro.evolutionx.build.version", "Evolution X"),
    ("org.pixelexperience.version", "Pixel Experience"),
    ("ro.pixelexperience.version", "Pixel Experience"),
    ("ro.havoc.version", "Havoc-OS"),
    ("ro.derp.version", "DerpFest"),
    ("ro.rising.version", "RisingOS"),
    ("ro.superior.version", "Superior OS"),
    ("ro.potato.version", "POSP"),
    ("ro.arrow.version", "ArrowOS"),
    ("ro.bliss.version", "BlissROMs"),
    ("ro.yaap.version", "YAAP"),
    ("ro.project_elixir.version", "Project Elixir"),
    ("ro.aosip.version", "AOSiP"),
    ("ro.cherish.version", "CherishOS"),
    ("ro.xtended.version", "Xtended"),
    ("ro.nusantara.version", "Nusantara"),
    ("ro.awaken.version", "AwakenOS"),
    ("ro.spark.version", "SparkOS"),
    ("ro.octavi.version", "Octavi OS"),
    ("ro.tipsy.version", "TipsyOS"),
    ("ro.stag.version", "StagOS"),
    ("ro.colt.version", "ColtOS"),
    ("ro.syberia.version", "Syberia OS"),
    ("ro.pixelplusui.version", "PixelPlusUI"),
    ("ro.riceos.version", "RiceDroid"),
    ("ro.modversion", "Custom"),
)

# Vendor skins shipped on retail firmware. These identify a stock ROM.
STOCK_SKIN_PROPS: Tuple[Tuple[str, str], ...] = (
    ("ro.miui.ui.version.name", "MIUI"),
    ("ro.mi.os.version.name", "HyperOS"),
    ("ro.build.version.oplusrom", "ColorOS"),
    ("ro.build.version.opporom", "ColorOS"),
    ("ro.oxygen.version", "OxygenOS"),
    ("ro.build.version.emui", "EMUI"),
    ("ro.build.version.magic", "MagicOS"),
    ("ro.vivo.os.version", "Funtouch OS"),
    ("ro.build.version.realmeui", "realme UI"),
    ("ro.tranos.version", "HiOS/XOS"),
    ("ro.build.version.sem", "One UI"),
)

STOCK = "stock"
CUSTOM = "custom"


def _sanitize_ref_component(value: str) -> str:
    """Reduce a string to something usable as a git branch name component."""
    value = _INVALID_REF_CHARS.sub("-", value.strip())
    value = re_compile(r"-{2,}").sub("-", value).strip("-.")

    # A ref component may not end in ".lock" nor be empty.
    if value.endswith(".lock"):
        value = value[: -len(".lock")]

    return value


def _sanitize_topic(value: str) -> str:
    """Reduce a string to a valid GitHub topic."""
    value = _INVALID_TOPIC_CHARS.sub("-", value.strip().lower())
    value = re_compile(r"-{2,}").sub("-", value).strip("-")

    return value[:MAX_TOPIC_LENGTH].strip("-")


def _normalize(value: str) -> str:
    """Lower-case and hyphenate a property for use in identifiers."""
    printable = "".join(char for char in value if char.isprintable())

    return printable.strip().lower().replace("_", "-")


@dataclass
class DeviceInfo:
    """Device and build information extracted from a dump's property files."""

    flavor: str = ""
    release: str = ""
    id: str = ""
    incremental: str = ""
    tags: str = ""
    platform: str = ""
    manufacturer: str = ""
    fingerprint: str = ""
    codename: str = ""
    brand: str = ""
    description: str = ""
    is_ab: bool = False
    rom_type: str = STOCK
    rom_name: str = ""
    rom_version: str = ""
    security_patch: str = ""
    model: str = ""
    extra_topics: List[str] = field(default_factory=list)

    @property
    def is_custom(self) -> bool:
        return self.rom_type == CUSTOM

    @property
    def rom_label(self) -> str:
        """Human readable ROM name, e.g. ``LineageOS 22.1`` or ``stock``."""
        if not self.rom_name:
            return "stock" if not self.is_custom else "custom"

        if self.rom_version:
            return f"{self.rom_name} {self.rom_version}"

        return self.rom_name

    @property
    def repo_name(self) -> str:
        """Repository name for the device.

        Dumps of the same device share a repository regardless of the ROM or
        Android release they carry; the branch is what distinguishes builds.
        """
        brand = _normalize(self.brand).replace("-", "_")
        codename = _normalize(self.codename).replace("-", "_")

        return f"{brand}_{codename}_dump"

    @property
    def branch_name(self) -> str:
        """Branch name for this specific build.

        Custom ROM builds are prefixed with the ROM slug so that they never
        collide with a stock build carrying the same description.
        """
        branch = _sanitize_ref_component(self.description or self.fingerprint)

        if self.is_custom and self.rom_name:
            slug = _sanitize_ref_component(_normalize(self.rom_name))
            if slug.lower() not in branch.lower():
                branch = f"{slug}-{branch}"

        return branch or "unknown"

    @property
    def github_description(self) -> str:
        """Repository description.

        A repository holds every build ever dumped for the device, so the
        description names the device only and stays stable across pushes.
        Build specifics live in the branch name and README.md.
        """
        name = self.model or self.codename
        parts: List[str] = []

        if name and self.codename and name != self.codename:
            parts.append(f"{name} ({self.codename})")
        elif name:
            parts.append(name)

        if self.manufacturer:
            parts.append(self.manufacturer)

        if self.platform:
            parts.append(self.platform)

        return " · ".join([*parts, "firmware dumps"])[:350]

    @property
    def topics(self) -> List[str]:
        """GitHub topics describing the device and the build."""
        candidates = [
            "firmware-dump",
            "android",
            _normalize(self.manufacturer),
            _normalize(self.brand),
            _normalize(self.codename),
            _normalize(self.platform),
        ]

        if self.release:
            candidates.append(f"android-{_normalize(self.release)}")

        candidates.append("custom-rom" if self.is_custom else "stock-rom")

        if self.rom_name:
            candidates.append(_normalize(self.rom_name))

        candidates.extend(self.extra_topics)

        topics: List[str] = []
        for candidate in candidates:
            topic = _sanitize_topic(candidate)

            # Topics must start with an alphanumeric character.
            if not topic or not topic[0].isalnum() or topic in topics:
                continue

            topics.append(topic)

        return topics[:MAX_TOPICS]

    def as_markdown(self) -> str:
        """Render the dump's README.md contents."""
        rows = (
            ("manufacturer", self.manufacturer),
            ("platform", self.platform),
            ("codename", self.codename),
            ("flavor", self.flavor),
            ("release", self.release),
            ("id", self.id),
            ("incremental", self.incremental),
            ("tags", self.tags),
            ("fingerprint", self.fingerprint),
            ("is_ab", str(self.is_ab).lower()),
            ("brand", self.brand),
            ("branch", self.branch_name),
            ("repo", self.repo_name),
            ("rom_type", self.rom_type),
        )

        lines = [f"# {self.description}", ""]
        lines.extend(f"- {name}: {value}" for name, value in rows)

        if self.rom_name:
            lines.append(f"- rom: {self.rom_label}")

        if self.security_patch:
            lines.append(f"- security_patch: {self.security_patch}")

        if self.model:
            lines.append(f"- model: {self.model}")

        return "\n".join(lines) + "\n"


def _codename_from_fingerprint(fingerprint: str) -> str:
    """Derive the codename from the device field of a build fingerprint.

    A fingerprint looks like ``google/caiman/caiman:15/AP4A.241205.013/...``.
    """
    parts = fingerprint.split("/")
    if len(parts) < 3:
        return ""

    codename = parts[2].split(":")[0]

    return "" if is_placeholder(codename) else codename


def _resolve_codename(store: PropStore, fingerprint: str) -> str:
    """Resolve the device codename, falling back to the build's own name.

    Reference firmware often leaves every ``ro.product.*`` device property a
    placeholder while still naming the device in ``ro.build.product``, which is
    why that is consulted before giving up on the fingerprint.
    """
    codename = store.find_chain(_CODENAME_CHAIN)
    if codename:
        return codename

    # ro.build.fota.version prefixes the codename to a hyphenated build tag.
    fota = store.find("ro.build.fota.version", _SYSTEM_ANY)
    if fota:
        return fota.split("-")[0]

    return store.find("ro.build.product", _VENDOR_SYSTEM_ANY) or _codename_from_fingerprint(
        fingerprint
    )


def _resolve_description(description: str, info: "DeviceInfo") -> str:
    """Return a description that identifies the build the dump came from.

    Some vendors set a bare version string such as ``V029`` as the build
    description. That neither says which build it is nor stays unique across
    releases, so it is rebuilt from the individually resolved properties, which
    each have their own fallback chain and are more reliable than a single
    vendor-maintained string.
    """
    rebuilt = " ".join(
        part for part in (info.flavor, info.release, info.id, info.incremental, info.tags) if part
    )

    if not description:
        return rebuilt

    if not rebuilt:
        return description

    # A description opening with a placeholder, such as "Unknown-user", names the
    # build but not the device. The resolved flavor is the better identifier.
    leading = description.split(maxsplit=1)[0].split("-")[0]
    if is_placeholder(leading) and info.flavor and not is_placeholder(info.flavor.split("-")[0]):
        return rebuilt

    # A usable description names the build, through either of its identifiers.
    if any(part and part in description for part in (info.id, info.incremental)):
        return description

    return rebuilt


def _detect_rom(store: PropStore, tags: str, flavor: str) -> Tuple[str, str, str]:
    """Identify whether the dump is a stock or custom ROM.

    Returns a ``(rom_type, rom_name, rom_version)`` triple.
    """
    for prop, name in CUSTOM_ROM_PROPS:
        version = store.find_anywhere(prop)
        if version:
            return CUSTOM, name, version

    for prop, name in STOCK_SKIN_PROPS:
        version = store.find_anywhere(prop)
        if version:
            return STOCK, name, version

    # Retail firmware is signed with release-keys. A test-keys build that also
    # advertises a non-user flavor is an AOSP-derived build of unknown origin.
    if tags and "release-keys" not in tags and flavor and not flavor.endswith("user"):
        return CUSTOM, "", ""

    return STOCK, "", ""


def extract_device_info(path: Path) -> DeviceInfo:
    """Extract device and build information from an extracted dump."""
    store = PropStore(path)

    info = DeviceInfo()

    info.flavor = store.find_chain(_FLAVOR_CHAIN) or ""
    info.release = store.find_chain(_RELEASE_CHAIN) or ""
    info.id = store.find_chain(_ID_CHAIN) or ""
    info.incremental = store.find_chain(_INCREMENTAL_CHAIN) or ""
    info.tags = store.find_chain(_TAGS_CHAIN) or ""
    info.platform = store.find_chain(_PLATFORM_CHAIN) or ""
    info.manufacturer = store.find_chain(_MANUFACTURER_CHAIN) or ""
    info.fingerprint = store.find_chain(_FINGERPRINT_CHAIN) or ""

    info.codename = _resolve_codename(store, info.fingerprint)

    brand = store.find_chain(_BRAND_CHAIN) or ""
    if not brand or brand == "OPPO":
        brand = store.find_chain(_BRAND_EUCLID_CHAIN) or brand
    if not brand and info.fingerprint:
        candidate = info.fingerprint.split("/")[0]
        brand = "" if is_placeholder(candidate) else candidate
    info.brand = brand or info.manufacturer

    info.description = _resolve_description(store.find_chain(_DESCRIPTION_CHAIN) or "", info)

    info.is_ab = (store.find_chain(_AB_CHAIN) or "false").lower() == "true"

    info.rom_type, info.rom_name, info.rom_version = _detect_rom(store, info.tags, info.flavor)

    info.security_patch = store.find_anywhere("ro.build.version.security_patch") or ""
    info.model = store.find_chain(_MODEL_CHAIN) or ""

    if not info.manufacturer:
        info.manufacturer = info.brand

    # Reference firmware can leave every brand property a placeholder. The
    # unfiltered manufacturer still names who built it, which keeps the
    # repository name stable and distinct from other unbranded devices.
    if not info.brand:
        info.brand = store.find_chain(_MANUFACTURER_CHAIN, skip_placeholders=False) or "unknown"

    if not info.manufacturer:
        info.manufacturer = info.brand

    return info
