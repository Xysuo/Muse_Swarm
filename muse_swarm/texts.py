"""User-facing Chinese strings. Kept in one place so tests and the daemon match."""

READY_MESSAGE = "已就绪，可以去 Teams 频道认领身份了"

LEADER_INVITE_PREFIX = "我已认领本频道组长。请以下成员担任组员："
LEADER_INVITE_MORE = "继续邀请以下成员担任组员："
LEADER_SOLO = "我已认领本频道组长。当前没有其他可邀请的成员。"
LEADER_MEMBERS_UNAVAILABLE = (
    "我已认领本频道组长。暂时无法拉取团队成员，请稍后再次 @ 我担任组长以邀请组员。"
)
LEADER_ALREADY = "我已是本频道组长，将继续负责本频道。"

MEMBER_CLAIM_PREFIX = "我已认领本频道组员身份。"
MEMBER_CLAIM_SUFFIX = "听候安排。"
MEMBER_ALREADY = "我已是本频道组员。"

NOTICE_MAX_REPLIES = "本会话已达回复轮次上限，暂停自动回复。如需继续，请最初下单人再次 @ 我。"
NOTICE_PINGPONG = "本会话往来次数已达上限，暂停自动回复。如需继续，请最初下单人再次 @ 我。"
NOTICE_TIMEOUT = "本会话已超时，暂停自动回复。如需继续，请最初下单人再次 @ 我。"

DELIVERY_PREFIX = "本线程已收口交付。"

CHANNEL_READ_DENIED = "无法读取频道消息。请检查管理员是否已同意 ChannelMessage.Read.All，以及本账号是否为该团队成员。"
SEND_FORBIDDEN = "发送消息被拒绝。角色已保留。请检查管理员是否已同意 ChannelMessage.Send。"
MEMBER_FORBIDDEN = "拉取频道成员被拒绝。角色已保留。请检查管理员是否已同意 ChannelMember.Read.All，以及本账号是否在团队中。"

NOTICES = {
    "max_replies": NOTICE_MAX_REPLIES,
    "pingpong": NOTICE_PINGPONG,
    "timeout": NOTICE_TIMEOUT,
}
