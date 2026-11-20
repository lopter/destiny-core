# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

#: The running generation of the master when the evaluation of the run
#: started. The value is the path of the settings file of the master.
PROPERTY_EVALUATING_GENERATION = "master_evaluating_generation"
#: A build request with this property does not start, and collapses only
#: with another held request, while its value is the running generation
#: of the master.
PROPERTY_HOLD = "master_hold"
