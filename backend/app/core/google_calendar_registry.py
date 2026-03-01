from __future__ import annotations

from dataclasses import dataclass
import unicodedata


@dataclass(frozen=True)
class GoogleCalendarRegistryItem:
    id: str
    summary: str
    agency: str
    appointment_type: str
    import_enabled: bool = True
    export_enabled: bool = True
    recep_only: bool | None = None  # None: n/a, True: only Recep, False: non-Recep
    default_hospital: str = ""
    default_procedure: str = ""
    default_patient_advisor: str = ""
    default_interpreter: str = ""
    default_hotel: str = ""
    default_transfer: str = ""


_GOOGLE_CALENDAR_COMFORTZONE_OPERATION_ID = (
    "83qlaqviquekf68l16cnaant68@group.calendar.google.com"
)
_GOOGLE_CALENDAR_COMFORTZONE_CONTROL_ID = (
    "3a0455e2d3fe0f976223e9ce9fef4a545758d49b93d8279255c2ca6cceeff3c3@group.calendar.google.com"
)
_GOOGLE_CALENDAR_REEM_OPERATION_ID = "r1qhp3tk4ristcomueu3f8364c@group.calendar.google.com"
_GOOGLE_CALENDAR_REEM_FILLER_BOTOX_ID = (
    "3svpif2jmvvudghhp20qq88jpg@group.calendar.google.com"
)
_GOOGLE_CALENDAR_REEM_CONTROL_ID = "u5q7br9l930psnqlev411s1fl4@group.calendar.google.com"
_GOOGLE_CALENDAR_REEM_CONSULTATION_ID = (
    "3i6cje9rjqu2569nn9n39t33oc@group.calendar.google.com"
)
_GOOGLE_CALENDAR_IM_FILLER_BOTOX_ID = "obbkbhjjead8kmrohukssjpahk@group.calendar.google.com"
_GOOGLE_CALENDAR_IM_OPERATION_ID = "d48162qu62i6u2at8imkvdi5n4@group.calendar.google.com"
_GOOGLE_CALENDAR_IM_CONTROL_ID = "j1f696etdnvbki9lso9hmso89k@group.calendar.google.com"
_GOOGLE_CALENDAR_IM_CONSULTATION_ID = "2jnc90cjk8baudvq0tn87kdh3c@group.calendar.google.com"
_GOOGLE_CALENDAR_IM_REVISION_ID = (
    "72fbdb2bcb8a36db9c4a33b6f62e11305fd7f62c2bda06cc7e327685e3122836@group.calendar.google.com"
)
_GOOGLE_CALENDAR_IM_LOCAL_GENERIC_ID = "c1bslfd1mb4kc9h55764th504o@group.calendar.google.com"
_GOOGLE_CALENDAR_IM_RECEP_OPERATION_ID = "ecqdoa2jbvoqq2br2jfkgiu1f0@group.calendar.google.com"
_GOOGLE_CALENDAR_IM_RECEP_CONTROL_ID = (
    "595bc09426c523e8dc4cdc59aba1b72125ff31e8f5c4cbc3721b7313e2cbcad2@group.calendar.google.com"
)
_GOOGLE_CALENDAR_IMEP_MAIN_ID = "imepestetik@gmail.com"
_GOOGLE_CALENDAR_BALAT_H_ID = "mqadan5hea8u1bs130mhoras9g@group.calendar.google.com"
_GOOGLE_CALENDAR_IM_FILLER_BOTOX_ALT_ID = (
    "pernebqqhdpp5lrd4p21pcofac@group.calendar.google.com"
)
_GOOGLE_CALENDAR_ESRA_GULHAN_ID = "5vk4fe2dhio1u6dpdn6ehg0n5c@group.calendar.google.com"
_GOOGLE_CALENDAR_GOKHAN_BIRCAN_ID = "99vfurmtplvoii0bg2n71q1jfg@group.calendar.google.com"
_GOOGLE_CALENDAR_IST_AESTHETIC_ID = "j6fnhpmpfsdaqgp9rrr5di6d3s@group.calendar.google.com"
_GOOGLE_CALENDAR_LIV_HOSPITAL_ID = "1nrn2sdf9vbi94rj6ivfe1gmdo@group.calendar.google.com"
_GOOGLE_CALENDAR_MELIKE_OCAL_ID = "mtmnds2daslb9ronceir8tbtbg@group.calendar.google.com"
_GOOGLE_CALENDAR_SAC_EKIMI_ID = "vufhot9frigopjneiaa6lmdmlc@group.calendar.google.com"
_GOOGLE_CALENDAR_SPECTRA_ID = "oamok26gmdcf95672kceic742o@group.calendar.google.com"
_GOOGLE_CALENDAR_TRANSFER_ID = "m9anl4g8k8ieq3snngm5j1jius@group.calendar.google.com"


GOOGLE_CALENDAR_REGISTRY: tuple[GoogleCalendarRegistryItem, ...] = (
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IMEP_MAIN_ID,
        summary="Imep estetik plastik cerrahi kliniği",
        agency="",
        appointment_type="note",
        import_enabled=True,
        export_enabled=False,
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_REEM_OPERATION_ID,
        summary="Reem Masri Ameliyat",
        agency="Reem Masri",
        appointment_type="operation",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_REEM_FILLER_BOTOX_ID,
        summary="Reem Masri Dolgu-Botox",
        agency="Reem Masri",
        appointment_type="filler_botox",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_REEM_CONTROL_ID,
        summary="Reem Masri Kontrol",
        agency="Reem Masri",
        appointment_type="control",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_REEM_CONSULTATION_ID,
        summary="Reem Masri- Muayene",
        agency="Reem Masri",
        appointment_type="consultation",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_COMFORTZONE_OPERATION_ID,
        summary="Comfortzone",
        agency="Comfort Zone Surgery İstanbul",
        appointment_type="operation",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_COMFORTZONE_CONTROL_ID,
        summary="Comfortzone- Kontrol",
        agency="Comfort Zone Surgery İstanbul",
        appointment_type="control",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IM_FILLER_BOTOX_ID,
        summary="ilker Manavbasi-dolgu-botoks",
        agency="IM Klinik",
        appointment_type="filler_botox",
        export_enabled=False,
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IM_FILLER_BOTOX_ALT_ID,
        summary="Dolgu-Botox",
        agency="IM Klinik",
        appointment_type="filler_botox",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IM_OPERATION_ID,
        summary="ilker Manavbasi-Ameliyat",
        agency="IM Klinik",
        appointment_type="operation",
        recep_only=False,
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IM_RECEP_OPERATION_ID,
        summary="Recep Cangır",
        agency="IM Klinik",
        appointment_type="operation",
        recep_only=True,
        default_patient_advisor="Recep Cangır",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IM_CONTROL_ID,
        summary="ilker Manavbaşı-Kontrol",
        agency="IM Klinik",
        appointment_type="control",
        recep_only=False,
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IM_RECEP_CONTROL_ID,
        summary="Recep Cangır- Kontrol",
        agency="IM Klinik",
        appointment_type="control",
        recep_only=True,
        default_patient_advisor="Recep Cangır",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IM_CONSULTATION_ID,
        summary="ilker manavbaşı-Muayene",
        agency="IM Klinik",
        appointment_type="consultation",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IM_LOCAL_GENERIC_ID,
        summary="KLINIK",
        agency="IM Klinik",
        appointment_type="local",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IM_REVISION_ID,
        summary="ilker Manavbaşı-Revizyon",
        agency="IM Klinik",
        appointment_type="operation",
        export_enabled=False,
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_BALAT_H_ID,
        summary="Balat H",
        agency="",
        appointment_type="operation",
        default_hospital="Balat Hastanesi",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_ESRA_GULHAN_ID,
        summary="Esra Gülhan",
        agency="Esra Gülhan",
        appointment_type="operation",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_GOKHAN_BIRCAN_ID,
        summary="Gökhan Bircan",
        agency="Gökhan Bircan",
        appointment_type="operation",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_IST_AESTHETIC_ID,
        summary="İstanbul Estetik Merkezi",
        agency="",
        appointment_type="operation",
        default_hospital="İstanbul Aesthetic Center",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_LIV_HOSPITAL_ID,
        summary="Liv Hospital",
        agency="",
        appointment_type="operation",
        default_hospital="Liv Hospital",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_MELIKE_OCAL_ID,
        summary="Melike Ocal",
        agency="Melike Ocal",
        appointment_type="operation",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_SAC_EKIMI_ID,
        summary="Saç Ekimi",
        agency="",
        appointment_type="operation",
        default_procedure="Saç Ekimi",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_SPECTRA_ID,
        summary="Spectra",
        agency="Spectra",
        appointment_type="operation",
    ),
    GoogleCalendarRegistryItem(
        id=_GOOGLE_CALENDAR_TRANSFER_ID,
        summary="TRANSFER",
        agency="IM Klinik",
        appointment_type="transfer",
        default_transfer="Transfer Takvimi",
    ),
)


def _normalize_key(value: str | None) -> str:
    text = unicodedata.normalize("NFKD", (value or "").strip().lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    for src, dst in (
        ("ı", "i"),
        ("ğ", "g"),
        ("ü", "u"),
        ("ş", "s"),
        ("ö", "o"),
        ("ç", "c"),
    ):
        text = text.replace(src, dst)
    return " ".join(text.split())


def _is_reem_agency(value: str | None) -> bool:
    return _normalize_key(value) == "reem masri"


def _is_comfort_agency(value: str | None) -> bool:
    key = _normalize_key(value)
    return "comfort" in key and "zone" in key


def _is_im_klinik_agency(value: str | None) -> bool:
    key = _normalize_key(value)
    return key in {"im klinik", "ilker manavbasi"} or "ilker manavbasi" in key


def _is_recep_advisor(value: str | None) -> bool:
    key = _normalize_key(value)
    return "recep" in key and "cangir" in key


def registry_item_by_id(calendar_id: str) -> GoogleCalendarRegistryItem | None:
    key = (calendar_id or "").strip()
    if not key:
        return None
    for item in GOOGLE_CALENDAR_REGISTRY:
        if item.id == key:
            return item
    return None


def registry_items() -> tuple[GoogleCalendarRegistryItem, ...]:
    return GOOGLE_CALENDAR_REGISTRY


def import_enabled_registry_items() -> tuple[GoogleCalendarRegistryItem, ...]:
    return tuple(item for item in GOOGLE_CALENDAR_REGISTRY if item.import_enabled)


def resolve_export_calendar_id(
    *,
    agency: str | None,
    hospital: str | None,
    procedure: str | None,
    transfer: str | None,
    appointment_type: str | None,
    patient_advisor: str | None,
) -> str:
    appt_type = (appointment_type or "").strip()
    recep = _is_recep_advisor(patient_advisor)
    agency_key = _normalize_key(agency)
    hospital_key = _normalize_key(hospital)
    procedure_key = _normalize_key(procedure)
    transfer_key = _normalize_key(transfer)

    # 1) Transfer-driven calendars.
    if transfer_key and "transfer" in transfer_key:
        for item in GOOGLE_CALENDAR_REGISTRY:
            if not item.export_enabled or item.appointment_type != appt_type:
                continue
            if item.default_transfer:
                return item.id

    # 1b) Explicit transfer appointment type.
    if appt_type == "transfer":
        for item in GOOGLE_CALENDAR_REGISTRY:
            if not item.export_enabled:
                continue
            if item.appointment_type == "transfer":
                return item.id

    # 2) Procedure-driven calendars (e.g. Saç Ekimi).
    if procedure_key:
        for item in GOOGLE_CALENDAR_REGISTRY:
            if not item.export_enabled or item.appointment_type != appt_type:
                continue
            if item.default_procedure and _normalize_key(item.default_procedure) == procedure_key:
                return item.id

    # 3) Hospital-driven calendars.
    if hospital_key:
        for item in GOOGLE_CALENDAR_REGISTRY:
            if not item.export_enabled or item.appointment_type != appt_type:
                continue
            if item.default_hospital and _normalize_key(item.default_hospital) == hospital_key:
                return item.id

    # 4) Exact agency-driven match (including IM Klinik Recep split).
    if agency_key:
        agency_candidates = [
            item
            for item in GOOGLE_CALENDAR_REGISTRY
            if item.export_enabled
            and item.appointment_type == appt_type
            and _normalize_key(item.agency) == agency_key
        ]
        for item in agency_candidates:
            if item.recep_only is None:
                return item.id
            if item.recep_only == recep:
                return item.id

    if _is_reem_agency(agency):
        for item in GOOGLE_CALENDAR_REGISTRY:
            if (
                item.export_enabled
                and item.agency == "Reem Masri"
                and item.appointment_type == appt_type
            ):
                return item.id
        raise ValueError(f"Reem Masri için '{appt_type}' tipinde Google takvim eşlemesi yok")

    if _is_comfort_agency(agency):
        for item in GOOGLE_CALENDAR_REGISTRY:
            if (
                item.export_enabled
                and item.agency == "Comfort Zone Surgery İstanbul"
                and item.appointment_type == appt_type
            ):
                return item.id
        raise ValueError(f"Comfort Zone için '{appt_type}' tipinde Google takvim eşlemesi yok")

    if _is_im_klinik_agency(agency):
        for item in GOOGLE_CALENDAR_REGISTRY:
            if not item.export_enabled:
                continue
            if item.agency != "IM Klinik" or item.appointment_type != appt_type:
                continue
            if item.recep_only is None:
                return item.id
            if item.recep_only == recep:
                return item.id
        raise ValueError(f"IM Klinik için '{appt_type}' tipinde Google takvim eşlemesi yok")

    raise ValueError("Bu randevunun acentası için Google takvim eşlemesi bulunamadı")
