# ADAO2 텔레그램 알림 봇 (Anubis Chain)

토큰: **Anubis DAO2 (ADAO2)** `0x7a242e5815c9b406dab597388f33c83bb0caa79e` (Anubis Chain, chainId 6714)

## 알림 종류

**1. 대량 매도 알림**: 누군가 DEX에서 **15개 이상** 매도하면 아래처럼 알림이 옵니다.
```
🚨 ADAO2 대량 매도 감지
판매수량: 15 ADAO2
TXID: 0x5c37c517...
매도 지갑주소: 0xe73ddc7e...
현재 판매수수료: 25%
```
- 판매수량은 지갑이 실제로 내놓은 양(수수료 포함)입니다. 수수료 25%면 페어에는 그중 75%만 들어갑니다.

**2. 판매수수료 변동 알림**: ADAO2 판매수수료가 바뀌면 바로 알려줍니다.
```
🔺 ADAO2 판매수수료 변동
20% → 25% (+5%p)
```

## 데이터 출처: 체인에서 직접 읽음

ave.ai나 코인게코는 거쳐서 오는 데이터라 지연이 있고, 코인게코에는 이 토큰이 거의 잡히지 않습니다.
그래서 **Anubis 공식 RPC(`rpc.anubispace.org`)에서 블록 데이터를 직접** 읽습니다. 가장 빠르고 정확하며 API 키도 필요 없습니다.

- DEX 페어: `0xb49e0c3685d9c0a4e4fdf1f56cf567de77b73a0f` (Uniswap V2 방식, ADAO2/`0xdfb6…0a3e`)
- 판매수수료: 토큰 컨트랙트 함수 `0x41744dd4()` ÷ `0xaaf5eb68()`(=100000)
  - 구현 컨트랙트 소스가 공개(검증)되어 있지 않아, 바이트코드를 분석하고 실제 매도 거래와 대조해서 찾았습니다.
  - 과거 값: 6% → 13% → 12% → 20% → **25%(2026-12-07 현재)**. 매번 실제 거래에서 떼어간 비율과 정확히 일치했습니다.

## 무료로 24시간 돌리기 (GitHub Actions)

이 저장소는 공개(public) 저장소라 GitHub Actions를 무료, 무제한으로 쓸 수 있습니다.

1. **봇 만들기**: 텔레그램에서 `@BotFather`에게 `/newbot`을 보내고 → 받은 **토큰**을 복사합니다.
2. **Chat ID 확인**: 만든 봇에게 아무 메시지나 보낸 뒤, 브라우저에서
   `https://api.telegram.org/bot<토큰>/getUpdates` 를 열고 `"chat":{"id": 숫자` 부분의 숫자를 복사합니다.
   (그룹방으로 받으려면 봇을 그룹에 초대한 뒤 같은 방법으로 확인합니다. 그룹 ID는 `-`로 시작합니다.)
3. GitHub 저장소 → **Settings → Secrets and variables → Actions → New repository secret**
   - `TELEGRAM_BOT_TOKEN` = 봇 토큰
   - `TELEGRAM_CHAT_ID` = Chat ID
   - (선택) **Variables** 탭에서 `MIN_SELL` = 알림 기준 수량 (기본 15)
4. 이 코드를 **기본 브랜치(main)** 에 머지합니다. 예약 실행(schedule)은 기본 브랜치에서만 동작합니다.
5. **Actions** 탭 → `ADAO2 monitor` → **Run workflow** 를 한 번 누릅니다. 텔레그램에 "✅ 모니터 시작"이 오면 성공입니다.

동작 방식: 한 번 실행하면 약 5시간 45분 동안 4초 간격으로 감시하고 종료합니다. 20분마다 다음 실행이 대기열에 올라가 있다가 바로 이어받습니다.
마지막으로 확인한 블록은 저장해 두기 때문에 교대하는 사이의 거래도 놓치지 않습니다.

⚠️ 알아둘 점
- GitHub는 저장소에 **60일간 커밋이 없으면 예약 실행을 자동으로 끕니다**. 메일이 오면 Actions 탭에서 다시 켜거나, 가끔 커밋을 하나 넣어 주세요.
- GitHub Actions 예약 실행은 붐비는 시간에 몇 분씩 늦게 시작될 수 있습니다. 놓친 블록은 다시 시작할 때 따라잡습니다 (최대 1시간 분량).
- 완전히 끊김 없이 돌리고 싶다면 아래의 무료 VM을 쓰세요.

## (대안) 무료 VM에서 상시 실행

Oracle Cloud Always Free나 Google Cloud e2-micro 무료 등급에서 돌릴 수 있습니다. 필요한 것은 Python 3뿐이고 추가 패키지는 없습니다.
```bash
git clone <이 저장소> && cd Adao2
cp .env.example .env   # 토큰 / Chat ID 입력
nohup python3 monitor.py > monitor.log 2>&1 &
```

## 테스트

텔레그램으로 보내지 않고, 최근 블록에서 감지되는 매도를 화면에 출력만 합니다.
```bash
python3 monitor.py test 3000
```

## 설정값 (환경변수)

| 이름 | 기본값 | 설명 |
|---|---|---|
| `MIN_SELL` | 15 | 매도 알림 기준 수량 |
| `POLL_SECONDS` | 4 | 확인 간격(초) |
| `RPC_URL` | https://rpc.anubispace.org | Anubis RPC |
| `PAIR_ADDRESS` | 0xb49e…3a0f | 감시할 DEX 페어 |
| `DRY_RUN` | 0 | 1이면 텔레그램 전송 없이 로그만 출력 |
