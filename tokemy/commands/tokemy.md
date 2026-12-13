---
description: Управление гардами Tokemy (/tokemy, /tokemy off, /tokemy status)
argument-hint: "[on|off|status]"
---

Управляй флагом отключения гардов Tokemy (`~/.zcode/tokemy/disabled`):

- Если `$ARGUMENTS` содержит `off`: выполни `mkdir -p ~/.zcode/tokemy && touch ~/.zcode/tokemy/disabled` и ответь одной строкой: `Tokemy guards OFF (MCP-инструменты доступны вручную; вернуть: /tokemy on)`.
- Если `$ARGUMENTS` содержит `status`: проверь наличие `~/.zcode/tokemy/disabled` и вызови `tokemy_state(action="stats")`.
- Иначе (`on` или пусто): выполни `rm -f ~/.zcode/tokemy/disabled` и ответь одной строкой: `Tokemy guards ON — строгая экономия токенов активна`.
