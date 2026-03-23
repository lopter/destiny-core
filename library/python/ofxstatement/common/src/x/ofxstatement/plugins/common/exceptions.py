# Copyright (c) 2017, Louis Opter <louis@opter.org>
#
# This file is part of ofxstatement-common.
#
# ofxstatement-common is free software: you can redistribute it and/or
# modify it under the terms of the GNU General Public License as
# published by the Free Software Foundation, version 3 of the License.
#
# ofxstatement-common is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
# General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

import ofxstatement.exceptions


class LocaleError(ofxstatement.exceptions.Abort):
    pass
