"""
ecg_metadata.py

Per-vendor extraction of each PDF's own text layer into a JSON-serializable
metadata dict, written alongside (not instead of) the CSV/overlay outputs.

Field pairing is anchored on known label text found in page.get_text(),
not naive sequential line pairing - label/value ordering genuinely varies
by vendor, and even within IMSP's own report some fields are
unit-value-label while others are label-value (see the line-by-line dumps
this was built from, in project memory). Every parser degrades to None on
a missing/unexpected field rather than raising.

v1: field extraction is best-effort per the 12 known test files. Expect to
revisit if a new file's layout doesn't match these anchors.
"""

import re
import json
import datetime

import fitz


_GARBAGE_LINE_RE = re.compile(r'^1{10,}$')


def _clean_lines(raw_text):
    lines = [l.strip() for l in raw_text.split("\n")]
    return [l for l in lines if not _GARBAGE_LINE_RE.match(l)]


def get_page_lines(pdf_path, page_index=0):
    doc = fitz.open(pdf_path)
    raw = doc[page_index].get_text()
    return _clean_lines(raw), raw


def _find(lines, pattern, start=0):
    rx = re.compile(pattern)
    for i in range(start, len(lines)):
        if rx.search(lines[i]):
            return i
    return None


def _at(lines, idx, offset=0):
    if idx is None:
        return None
    j = idx + offset
    if j < 0 or j >= len(lines):
        return None
    val = lines[j]
    return val if val else None


def _after_colon(line):
    if line is None or ':' not in line:
        return None
    val = line.split(':', 1)[1].strip()
    return val or None


# ---------------------------------------------------------------------
# Calibration declared in the PDF's own text - tried across all 3 known
# phrasings (IMSP, UMFCD, AUTH), independent of which vendor parser runs.
# ---------------------------------------------------------------------

# Decimal separator varies by report locale - confirmed on real files:
# most UMFCD/IMSP/AUTH reports use '.', but at least one UMFCD file
# (different originating hospital/device locale) uses ',' instead
# ("25,00 mm/sec", "5,0 mm/mV"). Accept either.
_NUM = r'\d+(?:[.,]\d+)?'

_CALIB_COMBINED = re.compile(
    rf'(?P<s>{_NUM})\s*mm/s\s+(?P<mv>{_NUM})\s*mm/mV'
)
_CALIB_S_ONLY = [
    re.compile(rf'^(?P<s>{_NUM})\s*mm/s$'),      # IMSP: "25mm/s"
    re.compile(rf'^(?P<s>{_NUM})\s*mm/sec$'),    # UMFCD: "25.00 mm/sec" / "25,00 mm/sec"
]
_CALIB_MV_ONLY = re.compile(rf'^(?P<mv>{_NUM})\s*mm/mV$')


def _to_float(num_str):
    return float(num_str.replace(',', '.'))


def detect_declared_calibration(lines):
    mm_per_s, mm_per_mV = None, None
    for line in lines:
        m = _CALIB_COMBINED.search(line)
        if m:
            return _to_float(m.group('s')), _to_float(m.group('mv'))
        if mm_per_s is None:
            for rx in _CALIB_S_ONLY:
                m = rx.match(line)
                if m:
                    mm_per_s = _to_float(m.group('s'))
                    break
        if mm_per_mV is None:
            m = _CALIB_MV_ONLY.match(line)
            if m:
                mm_per_mV = _to_float(m.group('mv'))
    return mm_per_s, mm_per_mV


# ---------------------------------------------------------------------
# Per-vendor parsers
# ---------------------------------------------------------------------

def parse_imsp(lines):
    d = {}
    date_idx = _find(lines, r'^\d{2}-\d{2}-\d{4}\s+\d{2}:\d{2}:\d{2}')
    d['recording_datetime'] = lines[date_idx].strip() if date_idx is not None else None

    calib_idx = _find(lines, r'^\d+(\.\d+)?mm/s$')
    diagnosis = []
    if date_idx is not None and calib_idx is not None:
        diagnosis = [l for l in lines[date_idx + 1:calib_idx] if l]
    d['diagnosis'] = diagnosis

    # Fixed order after the mm/s line for this report template:
    # mm/s, mm/mV, filter_band, mains_hz, device, algorithm, version, layout, confirmation
    d['filter_band'] = _at(lines, calib_idx, 2)
    d['mains_filter_hz'] = _at(lines, calib_idx, 3)
    d['device'] = _at(lines, calib_idx, 4)
    d['algorithm'] = _at(lines, calib_idx, 5)
    d['algorithm_version'] = _at(lines, calib_idx, 6)
    d['layout_string'] = _at(lines, calib_idx, 7)
    d['confirmation_status'] = _at(lines, calib_idx, 8)

    vr_idx = _find(lines, r'^Vent\. rate$')
    pr_idx = _find(lines, r'^PR interval$')
    qrs_idx = _find(lines, r'^QRS duration$')
    qtc_idx = _find(lines, r'^QT/QTc-Baz$')
    axes_idx = _find(lines, r'^P-R-T axes$')
    page_idx = _find(lines, r'^Page \d+ of \d+$')

    axes = [_at(lines, axes_idx, off) for off in (-3, -2, -1)]
    d['measurements'] = {
        'vent_rate_bpm': _at(lines, vr_idx, -1),
        'pr_interval_ms': _at(lines, pr_idx, -1),
        'qrs_duration_ms': _at(lines, qrs_idx, -1),
        'qt_qtc_baz_ms': _at(lines, qtc_idx, 1),
        'p_r_t_axes': axes if all(a is not None for a in axes) else None,
    }
    d['page_info'] = _at(lines, page_idx, 0)
    return d


def parse_umfcd(lines):
    d = {}
    born_idx = _find(lines, r'^Born:')
    d['patient'] = {
        'born': _at(lines, born_idx, 1),
        'demographics': _at(lines, born_idx, 2),
    }

    rec_idx = _find(lines, r'^Resting ECG')
    d['recording_info'] = _at(lines, rec_idx, 0)

    label_names = ['HR', 'RR', 'BP', 'P', 'PQ (PR)', 'QRS', 'QT', 'P axis',
                   'QRS axis', 'T axis', 'QTc(Baz)', 'Sokolow', 'Cornell', 'Romhilt']
    keymap = ['hr', 'rr', 'bp', 'p', 'pq_pr', 'qrs', 'qt', 'p_axis',
              'qrs_axis', 't_axis', 'qtc_baz', 'sokolow', 'cornell', 'romhilt']
    labels_start = _find(lines, r'^HR$')
    n = len(label_names)
    if labels_start is not None and labels_start + 2 * n <= len(lines):
        values = lines[labels_start + n:labels_start + 2 * n]
    else:
        values = [None] * n
    d['measurements'] = dict(zip(keymap, values))

    disclaimer_idx = _find(lines, r'AI interpretation')
    d['ai_disclaimer'] = _at(lines, disclaimer_idx, 0)

    tech_idx = _find(lines, r'^Technician:')
    diagnosis = []
    if disclaimer_idx is not None and tech_idx is not None:
        diagnosis = [l for l in lines[disclaimer_idx + 1:tech_idx] if l]
    d['diagnosis'] = diagnosis
    d['technician'] = _after_colon(_at(lines, tech_idx, 0))

    filter_idx = _find(lines, r'^Filter:')
    d['filter_settings'] = _at(lines, filter_idx, 0)
    page_idx = _find(lines, r'^Page:')
    d['page_info'] = _at(lines, page_idx, 0)
    device_idx = _find(lines, r'BTL CardioPoint')
    d['device'] = _at(lines, device_idx, 0)
    return d


def parse_auth(lines):
    d = {}
    layout_idx = _find(lines, r'^Resting ECG')
    d['report_layout_string'] = _at(lines, layout_idx, 0)

    pid_idx = _find(lines, r'^Patient ID:')
    d['patient_id'] = _after_colon(_at(lines, pid_idx, 0))

    date_idx = _find(lines, r'^\d{2}\.\d{2}\.\d{4}$')
    date_str = _at(lines, date_idx, 0)
    time_str = _at(lines, date_idx, 1)
    d['recording_datetime'] = f"{date_str} {time_str}" if date_str and time_str else date_str

    loc_idx = _find(lines, r'^Location:')
    d['location'] = _after_colon(_at(lines, loc_idx, 0))

    cp_idx = _find(lines, r'^Chest Pain:')
    d['chest_pain'] = _after_colon(_at(lines, cp_idx, 0))

    se_idx = _find(lines, r'^System Evaluation:')
    device_idx = _find(lines, r'GE CardioSoft')
    d['system_evaluation'] = (
        [l for l in lines[se_idx + 1:device_idx] if l]
        if se_idx is not None and device_idx is not None else None
    )
    d['device'] = _at(lines, device_idx, 0)

    calib_idx = _find(lines, r'mm/s.*mm/mV')
    calib_line = _at(lines, calib_idx, 0) or ''
    d['filter_band_hz'] = re.findall(r'(\d+)\s*Hz', calib_line) or None
    algo_match = re.search(r'(12SL\s*V\d+)', calib_line)
    d['algorithm_version'] = algo_match.group(1) if algo_match else None

    conf_idx = _find(lines, r'^(Unconfirmed|Confirmed)$')
    d['confirmation_status'] = _at(lines, conf_idx, 0)

    page_idx = _find(lines, r'^Page \d+$')
    d['page_info'] = _at(lines, page_idx, 0)

    md_idx = _find(lines, r'^Attending MD:')
    d['attending_md'] = _after_colon(_at(lines, md_idx, 0))

    def val(label_pattern, offset=1):
        return _at(lines, _find(lines, label_pattern), offset)

    measurements = {
        'vent_rate_bpm': val(r'^Vent\. Rate$'),
        'pr_interval_ms': val(r'^PR interval$'),
        'qrs_duration_ms': val(r'^QRS duration$'),
        'qt_qtc_b_ms': val(r'^QT / QTc\(B\)$'),
        'p_r_t_axes': val(r'^P-R-T axes$'),
        'p_duration_ms': val(r'^P duration$'),
        'rr_pp_interval_ms': val(r'^RR / PP interval$'),
        'sokolow_lyon_raw': val(r'^Sokolow-Lyon$'),
    }
    d['measurements'] = measurements if any(v is not None for v in measurements.values()) else None
    return d


def parse_mac600(lines):
    """GE MAC600 / 12SL, confirmed on one file ("4 by 2.5s + 1 rhythm ld").
    Value-then-label pairing, like IMSP. v1: best-effort on this one file;
    two short unexplained lines near the end ("__", "__c") are not
    interpreted - no guess is better than a wrong one."""
    d = {}
    layout_idx = _find(lines, r'^\d+ by [\d.]+s')
    d['report_layout_string'] = _at(lines, layout_idx, 0)

    id_idx = _find(lines, r'^ID:')
    d['patient_id'] = _after_colon(_at(lines, id_idx, 0))

    date_idx = _find(lines, r'^\d{2}-[A-Za-z]{3}-\d{4}$')
    date_str = _at(lines, date_idx, 0)
    time_str = _at(lines, date_idx, 1)
    d['recording_datetime'] = f"{date_str} {time_str}" if date_str and time_str else date_str

    def val(label_pattern, offset=-1):
        return _at(lines, _find(lines, label_pattern), offset)

    axes_idx = _find(lines, r'^P-R-T axes$')
    measurements = {
        'vent_rate_bpm': val(r'^Vent\. rate$'),
        'pr_interval_ms': val(r'^PR interval$'),
        'qrs_duration_ms': val(r'^QRS duration$'),
        'qt_qtc_ms': val(r'^QT/QTc$'),
        'p_duration_ms': val(r'^P duration$'),
        'rr_interval_ms': val(r'^RR interval$'),
        'p_r_t_axes': val(r'^P-R-T axes$'),
    }
    d['measurements'] = measurements if any(v is not None for v in measurements.values()) else None

    device_idx = _find(lines, r'^MAC600')
    d['diagnosis'] = (
        [l for l in lines[axes_idx + 1:device_idx] if l]
        if axes_idx is not None and device_idx is not None else None
    )
    d['device'] = _at(lines, device_idx, 0)

    algo_idx = _find(lines, r'12SL')
    d['algorithm_version'] = _at(lines, algo_idx, 0)

    filter_idx = _find(lines, r'^[\d.]+-\d+Hz$')
    d['filter_band'] = _at(lines, filter_idx, 0)

    mains_idx = _find(lines, r'^\d+Hz$', start=(filter_idx + 1) if filter_idx is not None else 0)
    d['mains_filter_hz'] = _at(lines, mains_idx, 0)

    return d


_VENDOR_PARSERS = {'imsp': parse_imsp, 'umfcd': parse_umfcd, 'auth': parse_auth, 'mac600': parse_mac600}


def _vendor_for_layout(layout_key):
    if layout_key == 'imsp':
        return 'imsp'
    if layout_key == 'umfcd':
        return 'umfcd'
    if layout_key == 'mac600':
        return 'mac600'
    if layout_key.startswith('auth'):
        return 'auth'
    raise ValueError(f"unknown vendor for layout key {layout_key!r}")


def build_metadata(pdf_path, layout_keys, pages, mm_per_s_used, mm_per_mV_used,
                    source_pdf_rel=None):
    """
    layout_keys: distinct layout keys involved (e.g. ['auth_sample4', 'auth_sample4_v']).
    pages: physical page indices actually used (e.g. [0, 1, 2, 3]).
    Text is read from `pages[0]` only - report-header/demographic fields
    repeat identically across a multi-page study (confirmed for AUTH
    Sample 4/5's calibration line), so reading page 0 is sufficient and
    avoids duplicate/contradictory fields from re-parsing every page.
    """
    vendor = _vendor_for_layout(layout_keys[0])
    page_index = pages[0] if pages else 0
    lines, _ = get_page_lines(pdf_path, page_index)

    vendor_fields = _VENDOR_PARSERS[vendor](lines)
    declared_s, declared_mv = detect_declared_calibration(lines)

    meta = {
        'source_pdf': source_pdf_rel or pdf_path,
        'vendor': vendor,
        'layout_keys': layout_keys,
        'pages_included': pages,
        'calibration_used_mm_per_s': mm_per_s_used,
        'calibration_used_mm_per_mV': mm_per_mV_used,
        'calibration_declared_mm_per_s': declared_s,
        'calibration_declared_mm_per_mV': declared_mv,
        'extraction_date': datetime.datetime.now().isoformat(timespec='seconds'),
    }
    meta.update(vendor_fields)
    return meta


def write_metadata_json(metadata, out_path):
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)
