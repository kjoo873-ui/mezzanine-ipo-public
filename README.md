# 딜스코프 공개본

개인 분류, 미분류 인수자, 원문 표, 원본 수집 이력을 제외한 별도 사본입니다.
기존 저장소를 공개하거나 기존 Git 이력을 병합하지 마세요.

- Node 22와 Python 3.12에서 실행합니다. 필요한 패키지는 requirements.txt에 있습니다.
- GitHub Actions Secrets에 DART_API_KEY를 등록합니다. KRX_API_KEY는 선택 사항입니다.
- 알림은 TELEGRAM_BOT_TOKEN과 TELEGRAM_CHAT_ID를 등록할 때만 전송합니다.
- 새 저장소에서 자동 수집이 정상 작동하는지 확인한 뒤 기존 예약 작업을 중지하세요.
- 원문 명의가 필요한 기관명 전용 재수집은 비공개본에서만 사용할 수 있습니다.
- 공개본은 처음부터 개인 배정 및 원문 분석 이력이 빠져 있어 정정 전후 분석에 한계가 있습니다.
- 원문을 재조회하려면 과거 데이터 백필의 refresh와 docs=1을 사용합니다.
- 배포 시 node scripts/build-site.mjs로 만든 dist만 사용합니다. 로컬 수집 직후 원본 폴더를 직접 올리지 마세요.
- 기존 Cloudflare Workers 연결은 자동 이전되지 않습니다.

## 운영 배포

이 저장소의 main 브랜치에서 기존 Cloudflare Worker `mezzanine-ipo-site`로 배포합니다. 저장소 이름과 Worker 이름이 다르므로 wrangler.jsonc의 name은 유지합니다.
평일 한국 시간 08시와 18시에 수집을 예약하며, 변경분이 main에 게시되면 Cloudflare 빌드가 시작됩니다. 배포 후 /data/status.json의 last_success를 확인합니다.
