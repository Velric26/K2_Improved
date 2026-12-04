"""CFS materials the calibrations accept, and the test settings for each material family.

The CFS reports a slot's material as "0" plus the material's id in Creality's material database
(/mnt/UDISK/creality/userdata/box/material_database.json on the K2, database version 1796045501).
The type is the database's material type, which is also the filament type Orca uses, so a slot
matches a filament preset of the same type.
"""

CFS_MATERIALS = {
    # Generic
    "000001": "PLA", "000002": "PLA", "000003": "PETG", "000004": "ABS", "000005": "TPU",
    "000006": "PLA-CF", "000007": "ASA", "000008": "PA", "000010": "BVOH", "000011": "PVA",
    "000013": "PET-CF", "000014": "PETG-CF", "000016": "PA-CF", "000019": "PP", "000020": "PET",
    "000027": "PETG-GF", "000040": "PLA-GF", "000041": "ABS-GF", "000042": "ABS-CF", "000043": "PETG-GF",
    "000044": "PC-CF", "000045": "ABS-FR",
    # Creality
    "001001": "PLA", "001002": "PLA", "001003": "PLA", "001004": "PLA", "001601": "PLA",
    "002001": "PLA-CF", "003001": "ABS", "004001": "PLA", "005001": "PLA", "006001": "PETG",
    "006002": "PETG", "006003": "PETG-CF", "006004": "PETG-GF", "006005": "PETG", "007001": "ABS",
    "008001": "PLA", "009001": "PLA", "009002": "PLA", "010001": "TPU", "012003": "PA-CF",
    "014001": "PLA", "015001": "PLA", "016001": "TPU", "019001": "ASA", "029001": "PLA",
}
MATERIAL_TYPES = frozenset(CFS_MATERIALS.values())

# Auto PA's first PA candidates are this centre ± 0.0100 in 0.0050 steps (ten-thousandths of a second).
# PETG and ABS are measured on this K2. The others are starting estimates until they have their own runs.
PA_CENTERS = {"PETG": 650, "ABS": 500, "PLA": 400}
DEFAULT_PA_CENTER = 500
# The legacy pressure sweep starts at this PA, in thousandths of a second.
SWEEP_CENTERS = {"PETG": 50, "ABS": 57, "PLA": 40}
DEFAULT_SWEEP_CENTER = 50
# Nozzle temperature for the command-line sweeps. Orca's requests always send the preset's temperature.
TEMPERATURES = {"PETG": 240, "ABS": 280, "PLA": 220}
DEFAULT_TEMPERATURE = 240


def codes_for(material):
    return tuple(code for code, kind in CFS_MATERIALS.items() if kind == material)


def family(material):
    """The base polymer: PLA-CF and PLA-GF are PLA, PETG-GF is PETG, ABS-FR is ABS."""
    return material.split("-", 1)[0]


def lookup(table, material, default):
    return table.get(material, table.get(family(material), default))
