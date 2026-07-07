"""Load carton cube from CartonCloud's product-master export (Task 9a).

STRICTLY CUBE-ONLY (Jake's decision): this loader only populates the cube
(``outer_cube_mm3`` / ``measurement_complete``). ``cartons_per_pallet``,
``inner_pack_qty`` and ``pickbench`` are always NaN/None — they are not
present on the product-master export and must come from a different source
(the capture-template pipeline in ``analysis.dim_loader``) if ever needed.

Ground truth about the sheet (verified against the real 449-row / 95-col
export, do not re-derive):

- ``pd.read_excel(path, sheet_name="Worksheet", header=0)``.
- Product code column: ``"Code"``.
- Active column: ``"Active"``, value ``"Yes"``.
- Dims live on the Each UoM. ``"Conversion Measurement (1)"`` is ``"Each"``
  for every row on the real sheet; the Each UoM's L/W/H are the FIRST
  occurrence of the ``"Length"`` / ``"Width"`` / ``"Height"`` columns
  (pandas suffixes the later conversion blocks ``.1``, ``.2``, ...). Values
  are in METRES.
- There is a ``"Volume (cubic Meters)"`` column but it is less complete and
  rounded — cube is always computed from L/W/H, never read from it.

This project has a metres/mm unit-confusion history (see CLAUDE.md /
DIMS_UOM_STATE.md), so a magnitude sanity check guards against a stray
mm-as-metres row: any row whose L*W*H exceeds ``max_m3`` is treated as a
probable unit error, not a real carton.
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

# Relative default location of the CC product-master export, relative to a
# repo root the caller supplies (or pass a full path directly to
# load_cc_dims).
PRODUCT_MASTER_REL = Path("data") / "dims" / "product-master.xlsx"

_MM3_PER_M3 = 1e9

# 1 cubic metre is already a very large carton; the real sheet's max is
# ~0.384 m^3. Anything above this ceiling is far more likely to be a
# unit-entry error (e.g. mm values sitting in a metres column) than a real
# product, so it's treated as unmeasured rather than silently accepted.
_DEFAULT_MAX_M3 = 2.0

_EACH_LABEL = "Each"

_OUTPUT_COLUMNS = (
    "product_code",
    "outer_cube_mm3",
    "cartons_per_pallet",
    "pickbench",
    "inner_pack_qty",
    "measurement_complete",
)


def each_cube_mm3(
    length_m: float | None,
    width_m: float | None,
    height_m: float | None,
    *,
    max_m3: float = _DEFAULT_MAX_M3,
) -> float | None:
    """Compute carton cube in mm^3 from Each-UoM L/W/H in metres.

    Returns ``None`` (rather than raising) when:
      - any dimension is missing (``None``/``NaN``), or
      - any dimension is not strictly positive, or
      - the resulting volume exceeds ``max_m3`` cubic metres (logged as a
        probable unit error rather than a real carton).
    """
    for dim in (length_m, width_m, height_m):
        if dim is None or pd.isna(dim):
            return None
        if dim <= 0:
            return None

    m3 = float(length_m) * float(width_m) * float(height_m)
    if m3 > max_m3:
        log.warning(
            "suspect carton volume %.4f m^3 exceeds sanity ceiling %.4f m^3 "
            "— treating as a unit error, not a real carton",
            m3, max_m3,
        )
        return None

    return m3 * _MM3_PER_M3


def load_cc_dims(path: Path | str) -> pd.DataFrame:
    """Load the CC product-master export into a cube-only dims DataFrame.

    Reads ``sheet_name="Worksheet"``, keeps only ``Active == "Yes"`` rows,
    and computes cube from the Each UoM's L/W/H (metres). Any row whose
    ``"Conversion Measurement (1)"`` isn't ``"Each"`` is logged and skipped,
    since the loader relies on that column being Each so that
    ``df["Length"]``/``df["Width"]``/``df["Height"]`` are guaranteed to be
    the Each block (pandas dedups the later conversion blocks to
    ``Length.1``, ``Length.2``, ...).

    Returns a DataFrame with exactly these columns:
        product_code, outer_cube_mm3, cartons_per_pallet, pickbench,
        inner_pack_qty, measurement_complete
    where ``cartons_per_pallet`` / ``inner_pack_qty`` are always NaN and
    ``pickbench`` is always None (this loader is cube-only by design).
    """
    path = Path(path)
    df = pd.read_excel(path, sheet_name="Worksheet", header=0)

    active = df[df["Active"] == "Yes"].copy()

    is_each = active["Conversion Measurement (1)"] == _EACH_LABEL
    n_skipped = int((~is_each).sum())
    if n_skipped:
        skipped_codes = active.loc[~is_each, "Code"].tolist()
        log.warning(
            "skipping %d active row(s) whose Conversion Measurement (1) "
            "is not 'Each' (dims block can't be trusted): %s",
            n_skipped, skipped_codes,
        )
    active = active[is_each]

    cubes: list[float | None] = []
    complete: list[bool] = []
    for length_m, width_m, height_m in zip(
        active["Length"], active["Width"], active["Height"]
    ):
        cube = each_cube_mm3(length_m, width_m, height_m)
        cubes.append(cube)
        complete.append(cube is not None)

    out = pd.DataFrame({
        "product_code": active["Code"].astype(str).str.strip().values,
        "outer_cube_mm3": pd.array(cubes, dtype="float64"),
        "cartons_per_pallet": np.nan,
        "pickbench": None,
        "inner_pack_qty": np.nan,
        "measurement_complete": pd.array(complete, dtype="bool"),
    })

    out = out.drop_duplicates(subset="product_code", keep="first").reset_index(drop=True)

    n_measured = int(out["measurement_complete"].sum())
    log.info(
        "loaded cube-only dims for %d active SKUs from %s (%d measured, %d unmeasured)",
        len(out), path.name, n_measured, len(out) - n_measured,
    )

    return out[list(_OUTPUT_COLUMNS)]
