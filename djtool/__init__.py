"""DJ Track Tool: find, verify, analyze and tag tracks for DJ software."""

__version__ = "0.1.0"

import os as _os

# numpy starts one thread per core when it loads and ignores the limits set later (util.gentle). A few are as fast here.
for _name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    _os.environ.setdefault(_name, "4")
