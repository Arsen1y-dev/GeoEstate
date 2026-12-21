#!/bin/bash
set -euo pipefail
password="$HOME/.config/geoestate/admin-password"
if [ ! -r "$password" ]; then printf '%s\n' 'Пароль не найден. Обратитесь к администратору GeoEstate.'; exit 1; fi
printf 'Открываю защищённый вход. Пароль на 60 секунд скопирован в буфер обмена. Вставьте его в поле пароля; при желании сохраните в менеджере паролей.\n'
/usr/bin/pbcopy < "$password"
/usr/bin/open 'https://95.170.96.134/admin/'
(sleep 60; if /usr/bin/pbpaste | /usr/bin/cmp -s - "$password"; then printf '' | /usr/bin/pbcopy; fi) </dev/null >/dev/null 2>&1 &
