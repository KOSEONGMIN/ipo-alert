// 이 코드가 보여주는 것: 웹 푸시의 세 가지 함정을 각각 처리하는 클라이언트 패턴.
// (1) 환경별 지원 여부를 사전 판정해 "왜 안 되는지"를 사용자 언어로 안내
// (2) 서비스 워커 등록 직후 토큰을 요청하면 실패하는 레이스 → ready를 명시적으로 대기
// (3) 포그라운드에서는 FCM이 알림을 자동 표시하지 않음 → showNotification 우선 + 폴백
//
// firebaseConfig / vapidKey는 별도 설정 파일에서 주입된다. [비공개: 실제 설정값]
import { getToken, onMessage } from 'firebase/messaging';

/**
 * (1) 현재 환경이 웹 푸시를 지원하는지 사전 판정.
 * - HTTPS(또는 localhost) 보안 컨텍스트 필요
 * - Notification / ServiceWorker / PushManager API 필요
 * - iOS Safari는 홈 화면에 추가한 PWA(iOS 16.4+)에서만 지원
 */
export const getPushSupport = () => {
  if (typeof window === 'undefined') return { ok: false, reason: '지원되지 않는 환경입니다.' };
  if (!window.isSecureContext) {
    return {
      ok: false,
      reason: 'HTTPS 보안 연결에서만 알림을 사용할 수 있습니다. (현재 HTTP 접속)',
    };
  }
  if (typeof Notification === 'undefined' || !('serviceWorker' in navigator) || !('PushManager' in window)) {
    return {
      ok: false,
      reason: '이 브라우저에서는 웹 푸시를 지원하지 않습니다.\niPhone은 "홈 화면에 추가"로 설치한 뒤(iOS 16.4+) 알림을 받을 수 있습니다.',
    };
  }
  return { ok: true, reason: '' };
};

/**
 * (2) 권한 요청 → 서비스 워커 등록 → 활성화 대기 → 토큰 발급.
 * getToken은 "활성" 서비스 워커를 요구한다. 등록 직후 바로 호출하면
 * 활성화 전이라 간헐적으로 실패하므로 ready를 반드시 기다린다.
 */
export const requestNotificationPermission = async () => {
  const support = getPushSupport();
  if (!support.ok) throw new Error(support.reason);

  const permission = await Notification.requestPermission();
  if (permission !== 'granted') return null; // 권한 거부 → 호출부에서 안내

  const registration = await navigator.serviceWorker.register('/firebase-messaging-sw.js');
  await navigator.serviceWorker.ready; // ← 레이스 방지의 핵심

  const currentToken = await getToken(messaging, {
    vapidKey,
    serviceWorkerRegistration: registration,
  });
  if (!currentToken) {
    throw new Error('FCM 토큰이 발급되지 않았습니다. VAPID 키/네트워크를 확인하세요.');
  }
  return currentToken;
};

/**
 * (3) 포그라운드 수신 처리. 앱이 열려 있으면 FCM이 알림을 자동 표시하지 않는다.
 * new Notification()은 일부 모바일 환경에서 조용히 실패하므로
 * 서비스 워커의 showNotification()을 우선 사용하고, 실패 시 폴백한다.
 */
export const setupForegroundMessageListener = (callback: (payload: any) => void) => {
  if (!getPushSupport().ok) return; // 미지원 환경에서는 조용히 스킵

  onMessage(messaging, async (payload: any) => {
    callback(payload);
    if (Notification.permission !== 'granted') return;

    const title = payload.notification?.title || 'IPO Alert';
    const body = payload.notification?.body || '새로운 알림이 있습니다.';

    try {
      const registration =
        (await navigator.serviceWorker.getRegistration('/firebase-messaging-sw.js')) ||
        (await navigator.serviceWorker.ready);

      if (registration) {
        await registration.showNotification(title, {
          body,
          data: payload.data,
          tag: 'ipo-alert-foreground', // 같은 tag 알림은 교체됨 → 중복 표시 방지
          requireInteraction: true,
        });
      } else {
        new Notification(title, { body, tag: 'ipo-alert-foreground' });
      }
    } catch {
      try {
        new Notification(title, { body });
      } catch {
        // 알림 표시 실패는 앱 동작에 영향을 주지 않는다
      }
    }
  });
};
