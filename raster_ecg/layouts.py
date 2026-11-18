"""Registry of known ECG report layouts. Add an entry when a scan in a new layout arrives; the pipeline refuses
(rather than guesses) when the detected structure matches no registered layout."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Layout:
    name: str
    rows: tuple            # lead names per column, per row (standard 12-lead block)
    rhythm: tuple          # full-width rhythm strip(s) below the block, top to bottom
    col_seconds: float     # time covered by one column
    rhythm_seconds: float  # time covered by a rhythm strip

    @property
    def n_columns(self):
        return len(self.rows[0])

    @property
    def n_rows(self):
        return len(self.rows) + len(self.rhythm)


# Reference scans: 3 rows x 4 columns of 2.5 s + a 10 s lead-II rhythm strip, one calibration pulse per row.
STANDARD_3X4_RHYTHM = Layout(
    name="3x4+rhythm",
    rows=(("I", "aVR", "V1", "V4"),
          ("II", "aVL", "V2", "V5"),
          ("III", "aVF", "V3", "V6")),
    rhythm=("rhythm",),
    col_seconds=2.5,
    rhythm_seconds=10.0,
)

LAYOUTS = {STANDARD_3X4_RHYTHM.name: STANDARD_3X4_RHYTHM}
