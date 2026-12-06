#!/usr/bin/env bash
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Records file count and bytes of the writable Gradle dependency artifact cache.
set -euo pipefail
phase="$1"
dir="$2"
root="${HOME}/.gradle/caches/modules-2/files-2.1"
files=0
bytes=0
if [[ -d "${root}" ]]; then
  files=$(find "${root}" -type f | wc -l)
  bytes=$(du -sb "${root}" | cut -f1)
fi
mkdir -p "${dir}"
printf '{"phase":"%s","at":%s,"files":%s,"bytes":%s,"roDepCache":"%s"}\n' \
  "${phase}" "$(date +%s%3N)" "${files}" "${bytes}" "${GRADLE_RO_DEP_CACHE:-}" > "${dir}/deps-${phase}.json"
