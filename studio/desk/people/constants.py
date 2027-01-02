SCHEMA = "people-events/v1"
KINDS = dict(partner="伴侣", friend="朋友", family="家人", romantic_interest="暧昧",
             non_romantic_intimate="非恋爱亲密", colleague="同事", former_colleague="前同事",
             classmate="同学", hierarchy="上级", collaborator="合作伙伴", client="客户",
             introducer="介绍人", other="其他", teammate="队友", coach="教练")
REVERSE = dict(hierarchy="下级", introducer="被介绍人", coach="学员")
TOPICS = (
    (("比赛", "训练", "运动会", "接力赛"), {"teammate", "coach"}),
    (("上课", "课堂", "作业"), {"classmate", "老师"}),
    (("上班", "公司", "团建"), {"colleague", "client"}),
)
FIELDS = {
    "head": "type schema made_by made_at",
    "person": "type id name aliases links",
    "relation": "type id person kind label from to ended direction links",
    "meeting": "type key person date place event relation basis",
    "withdraw": "type target key reason",
}
TIMEOUT = 30

# Local recognition thresholds, 待校准.
FACE_MIN_PIXELS = 60
SELF_SIMILARITY = .84
SELF_MARGIN = .03
QUESTION_SIMILARITY = .86
SELF_NEIGHBOURS = 10
OTHER_NEIGHBOURS = 5
PRINT_HEADER = b"\x00\x02\x00\x00\x80\x00\x00\x00"
EXAM_SIZE = 300
