"""get_friend_list — 返回已映射的用户列表"""

from __future__ import annotations

from typing import Any

from ..base_action import BaseAction


class GetFriendListAction(BaseAction):
    """get_friend_list — 返回已映射的用户列表"""

    async def execute(self, params: dict[str, Any], echo: str | None = None) -> dict[str, Any]:
        friends = []
        mapper = self._ctx.id_mapper
        if mapper is None:
            return self._fail('ID 映射器不可用', echo=echo)
        for qq_id in await mapper.list_ids('user'):
            friends.append(
                {
                    'user_id': qq_id,
                    'nickname': str(qq_id),
                    'remark': '',
                }
            )
        return self._ok(friends, echo=echo)
