from __future__ import annotations

import pandas as pd
import pytest

from cc_client.client import CartonCloudError
from wave_runner import address_profile_age_days, load_address_profile


def test_missing_profile_raises_rebuild_message(tmp_path):
    with pytest.raises(CartonCloudError, match="rebuild history"):
        load_address_profile(tmp_path)
    assert address_profile_age_days(tmp_path) is None


def test_present_profile_loads_and_reports_age(tmp_path):
    p = tmp_path / "data" / "dispatch" / "address_profile.parquet"
    p.parent.mkdir(parents=True)
    pd.DataFrame([{"address_key": "a", "order_count": 6,
                   "median_pallet_fraction": 0.7,
                   "is_habitually_large": True}]).to_parquet(p, index=False)
    prof = load_address_profile(tmp_path)
    assert prof.iloc[0].is_habitually_large
    assert address_profile_age_days(tmp_path) is not None
