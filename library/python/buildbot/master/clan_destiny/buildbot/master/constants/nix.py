# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Property names for the nix steps.

The names have no technology prefix. Import them with `as` and add the
prefix, for example `PROPERTY_NIX_COMMIT`. The property values have a
prefix, because all properties of a build share one namespace.
"""

PROPERTY_COMMIT = "nix_commit"
#: The store path of the flake source that the evaluator read.
PROPERTY_SOURCE_PATH = "nix_source_path"
PROPERTY_DRV_PATH = "nix_drv_path"
PROPERTY_OUT_PATH = "nix_out_path"
PROPERTY_SIGNED_BY = "nix_signed_by"
#: The attribute that failed to evaluate, and its error. The dummy
#: builder shows them as a failed build.
PROPERTY_ATTR = "nix_attr"
PROPERTY_ERROR = "nix_error"
