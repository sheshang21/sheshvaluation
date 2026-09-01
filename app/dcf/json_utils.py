"""
dcf_engine's result dicts are built for Jinja rendering, not JSON — they
routinely contain numpy scalars (np.float64), numpy arrays, pandas
Timestamps, and plain `date`/`datetime` objects, none of which
`json.dumps`/Flask's `jsonify` handle natively. This walks a result dict
and converts it into something the JSON encoder is happy with, without
having to touch dcf_engine itself.
"""
import datetime
import math

import numpy as np


def to_jsonable(obj):
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (np.floating,)):
        val = float(obj)
        return val if math.isfinite(val) else None
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, np.ndarray):
        return [to_jsonable(v) for v in obj.tolist()]
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(v) for v in obj]
    # pandas Series/DataFrame/Timestamp and anything else with a
    # tolist()/to_dict() — try the common escape hatches before giving up
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    if hasattr(obj, "tolist"):
        return to_jsonable(obj.tolist())
    if hasattr(obj, "to_dict"):
        return to_jsonable(obj.to_dict())
    # Last resort: stringify rather than let jsonify blow up the whole response
    return str(obj)
