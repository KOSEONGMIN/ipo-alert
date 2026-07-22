# 이 코드가 보여주는 것: FCM 멀티캐스트 발송 결과를 토큰 단위로 검사해서
# 무효화된(UNREGISTERED) 토큰을 발송 경로 안에서 즉시 정리하는 패턴.
#
# 기기 교체·브라우저 데이터 삭제로 죽은 토큰은 조용히 쌓인다. 별도 배치를 돌리는
# 대신 "보낼 때마다 목록이 자체 정화"되게 해서 정리 작업 자체를 없앴다.
# (토큰 값·자격 증명은 코드에 존재하지 않는다 — 전부 DB와 환경 변수에서 온다)
from firebase_admin import messaging


def send_notification_to_multiple(tokens: list, title: str, body: str, data: dict = None):
    """여러 FCM 토큰으로 멀티캐스트 푸시를 발송하고 토큰별 결과를 반환한다."""
    message = messaging.MulticastMessage(
        notification=messaging.Notification(title=title, body=body),
        data=data or {},
        tokens=tokens,
    )
    response = messaging.send_each_for_multicast(message)
    print(f"✅ {response.success_count} messages sent successfully")
    if response.failure_count > 0:
        print(f"⚠️  {response.failure_count} messages failed")
    return response


def notify_subscribers(db, title: str, body: str, data: dict):
    """활성 구독자 전체에게 발송하고, 죽은 토큰은 그 자리에서 비활성화한다."""
    active_users = db.query(User).filter(User.is_active == True).all()
    if not active_users:
        return

    tokens = [user.fcm_token for user in active_users]
    response = send_notification_to_multiple(tokens=tokens, title=title, body=body, data=data)

    # 토큰별 응답을 순회하며 등록 해제된 토큰을 정리한다.
    # (사용자가 재구독하면 새 토큰이 발급되고, 옛 토큰은 UNREGISTERED가 된다)
    pruned = 0
    for idx, resp in enumerate(response.responses):
        if resp.success:
            continue
        exc = resp.exception
        if isinstance(exc, (messaging.UnregisteredError, messaging.SenderIdMismatchError)):
            active_users[idx].is_active = False  # 삭제 대신 비활성화 — 이력 보존
            pruned += 1
            print(f"  🧹 Deactivated dead token: {tokens[idx][:10]}... ({type(exc).__name__})")

    if pruned:
        db.commit()
        print(f"🧹 Pruned {pruned} dead token(s)")
