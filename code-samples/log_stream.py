# 이 코드가 보여주는 것: stdout을 Tee로 감싸 모든 print() 출력을 SSE 구독자에게
# 실시간 복제하는 개발용 로그 스트림. bounded queue로 느린 소비자가 서버를 막지 못하게 한다.
#
# 배포된 컨테이너의 크롤링 진행 상황을 SSH 접속 없이 브라우저 관리자 패널에서
# 실시간으로 볼 수 있게 해준다. (원본 그대로, 비밀 없음)
import sys
import threading
import queue

_subscribers = []
_lock = threading.Lock()
_installed = False


def subscribe():
    q = queue.Queue(maxsize=2000)
    with _lock:
        _subscribers.append(q)
    return q


def unsubscribe(q):
    with _lock:
        if q in _subscribers:
            _subscribers.remove(q)


def publish(line):
    with _lock:
        subs = list(_subscribers)
    for q in subs:
        try:
            q.put_nowait(line)
        except queue.Full:
            # 느린 소비자는 유실 허용 (dev 편의 기능이므로 서버를 절대 블로킹하지 않는다)
            pass


class _Tee:
    """원본 stdout에 그대로 쓰면서, 줄 단위로 구독자에게도 publish."""

    def __init__(self, original):
        self._original = original
        self._buf = ""

    def write(self, data):
        self._original.write(data)
        self._buf += data
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                publish(line)

    def flush(self):
        self._original.flush()

    def __getattr__(self, name):
        return getattr(self._original, name)


def install():
    """stdout Tee 설치 (중복 설치 방지)."""
    global _installed
    if _installed:
        return
    sys.stdout = _Tee(sys.stdout)
    _installed = True


# ---------------------------------------------------------------------------
# FastAPI 쪽 소비자 (발췌): SSE 엔드포인트가 큐를 읽어 브라우저로 스트리밍한다.
# EventSource는 커스텀 헤더를 못 보내므로 관리자 키는 쿼리 파라미터로 검증한다.
# ---------------------------------------------------------------------------
#
# def event_gen():
#     q = log_stream.subscribe()
#     try:
#         yield "retry: 3000\n\n"
#         while True:
#             try:
#                 line = q.get(timeout=15)
#                 yield f"data: {json.dumps({'line': line}, ensure_ascii=False)}\n\n"
#             except queue.Empty:
#                 yield ": keepalive\n\n"   # 연결 유지용 주석 프레임
#     finally:
#         log_stream.unsubscribe(q)
#
# return StreamingResponse(
#     event_gen(),
#     media_type="text/event-stream",
#     headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
# )
