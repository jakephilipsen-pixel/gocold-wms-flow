"""Tests for build_history.py report generation — dependency-free Markdown table."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd
import pytest


def _load_build_history():
    """Load build_history module via importlib (scripts/ is not a package)."""
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "build_history.py"
    spec = importlib.util.spec_from_file_location("build_history", script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestMdTable:
    """Tests for the _md_table dependency-free Markdown renderer."""

    def test_import_no_tabulate_required(self):
        """Verify the script imports successfully without tabulate installed."""
        # This will fail if any top-level imports require tabulate
        module = _load_build_history()
        assert hasattr(module, "_md_table"), "Script should define _md_table function"

    def test_md_table_with_data(self):
        """Render a 2-row, 3-column DataFrame as a pipe table."""
        module = _load_build_history()
        df = pd.DataFrame({
            "address": ["100 Smith St", "200 Jones Ave"],
            "delivery_run": ["RUN001", "RUN002"],
            "run_sheet": ["SHEET_A", "SHEET_B"],
        })

        result = module._md_table(df)

        # Should have header, separator, and 2 data lines
        lines = result.split("\n")
        assert len(lines) == 4, f"Expected 4 lines, got {len(lines)}: {lines}"

        # Verify header
        assert "address" in lines[0]
        assert "delivery_run" in lines[0]
        assert "run_sheet" in lines[0]
        assert " | " in lines[0], "Header should use pipe separator"

        # Verify separator (all dashes)
        assert all(c in "- |" for c in lines[1]), f"Separator should be dashes/pipes: {lines[1]}"

        # Verify data rows
        assert "100 Smith St" in lines[2]
        assert "RUN001" in lines[2]
        assert "200 Jones Ave" in lines[3]
        assert "RUN002" in lines[3]

    def test_md_table_empty_dataframe(self):
        """Empty DataFrame returns a graceful fallback without raising."""
        module = _load_build_history()
        df = pd.DataFrame({"col1": [], "col2": []})

        result = module._md_table(df)

        # Should return a non-crash value
        assert isinstance(result, str)
        assert result == "(none)", f"Empty DataFrame should return '(none)', got '{result}'"

    def test_md_table_single_row(self):
        """Single-row DataFrame renders correctly."""
        module = _load_build_history()
        df = pd.DataFrame({"name": ["Alice"], "age": [30]})

        result = module._md_table(df)

        lines = result.split("\n")
        assert len(lines) == 3  # header, separator, one data row
        assert "name" in lines[0]
        assert "age" in lines[0]
        assert "Alice" in lines[2]
        assert "30" in lines[2]

    def test_md_table_handles_special_chars(self):
        """Values with pipes are rendered as-is (caller's responsibility to escape)."""
        module = _load_build_history()
        df = pd.DataFrame({
            "col1": ["a|b", "c"],
        })

        result = module._md_table(df)

        # Should render without crashing; pipes in data are preserved
        assert "a|b" in result
