#!/usr/bin/env dash
#
# This file is part of openmediavault-qnap.
#
# openmediavault-qnap is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# any later version.
#
# openmediavault-qnap is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with openmediavault-qnap. If not, see <http://www.gnu.org/licenses/>.

set -e

. /usr/share/openmediavault/scripts/helper-functions

# LCD pages, start page and cycling (8.0.15).
xpath="/config/services/qnap"
if ! omv_config_exists "${xpath}/lcdstart"; then
	omv_config_add_key "${xpath}" "lcdstart" "status"
fi
if ! omv_config_exists "${xpath}/lcdcycle"; then
	omv_config_add_key "${xpath}" "lcdcycle" "0"
fi
if ! omv_config_exists "${xpath}/lcdtemps"; then
	omv_config_add_key "${xpath}" "lcdtemps" "1"
fi
if ! omv_config_exists "${xpath}/lcdfans"; then
	omv_config_add_key "${xpath}" "lcdfans" "1"
fi
if ! omv_config_exists "${xpath}/lcdcpu"; then
	omv_config_add_key "${xpath}" "lcdcpu" "1"
fi
if ! omv_config_exists "${xpath}/lcdgpu"; then
	omv_config_add_key "${xpath}" "lcdgpu" "1"
fi
if ! omv_config_exists "${xpath}/lcdpools"; then
	omv_config_add_key "${xpath}" "lcdpools" "1"
fi
if ! omv_config_exists "${xpath}/lcdnetwork"; then
	omv_config_add_key "${xpath}" "lcdnetwork" "1"
fi
if ! omv_config_exists "${xpath}/lcddisks"; then
	omv_config_add_key "${xpath}" "lcddisks" "0"
fi
if ! omv_config_exists "${xpath}/lcdclock"; then
	omv_config_add_key "${xpath}" "lcdclock" "0"
fi
if ! omv_config_exists "${xpath}/lcduptime"; then
	omv_config_add_key "${xpath}" "lcduptime" "0"
fi
if ! omv_config_exists "${xpath}/lcdsystem"; then
	omv_config_add_key "${xpath}" "lcdsystem" "0"
fi
if ! omv_config_exists "${xpath}/lcdschedule"; then
	omv_config_add_key "${xpath}" "lcdschedule" "0"
fi
if ! omv_config_exists "${xpath}/lcdon"; then
	omv_config_add_key "${xpath}" "lcdon" "07:00"
fi
if ! omv_config_exists "${xpath}/lcdoff"; then
	omv_config_add_key "${xpath}" "lcdoff" "23:00"
fi

exit 0
