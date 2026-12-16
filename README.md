📌 프로젝트 개요

**원격 근무용 업무 처리 확인 시스템**은 원격 근무 중 업무 배정·상태·마감·결과 검토와 공지·채팅·근태를 한곳에서 관리하는 팀 프로젝트입니다. 직원과 관리자는 C# WinForms 데스크톱 프로그램 또는 웹 화면으로 같은 서버에 접속합니다.

관리자는 업무를 등록하고 담당자·관리자·마감일을 지정하며, 직원은 업무를 수락하고 결과물을 제출합니다. 제출된 결과는 지정된 검토자가 승인·반려하고, 반려된 업무는 재작업을 거쳐 다시 제출됩니다. 업무 취소와 마감 연장도 요청·승인 흐름으로 처리됩니다.

또한 라즈베리파이 지문 센서로 근무 중 **재석 확인**을 하고, 웹캠 손 검출·조도 변화로 자리 비움을 확인하며, 연차 신청·승인과 출퇴근 기록을 관리합니다.

> 팀 저장소의 담당별 구현·검토 이력은 [`PROJECT_LOG.md`](PROJECT_LOG.md)에 보관했습니다.

## 🎥 시연 영상 및 화면

[![시연 영상](https://img.youtube.com/vi/H05IDLOPDHU/hqdefault.jpg)](https://youtu.be/H05IDLOPDHU)

▶ 시연 영상: https://youtu.be/H05IDLOPDHU

| 화면 | 소개 |
|------|------|
| ![로그인](Preview/LoginForm.png) | 로그인 |
| ![메인](Preview/MainForm.png) | 메인 화면 — 기능별 메뉴와 근무 상태 |
| ![업무 요청](Preview/AdminTaskRequests.png) | 관리자 업무 요청함 |
| ![관리 업무](Preview/AdminManagedTasks.png) | 관리자가 지정된 업무 목록 |
| ![결과 제출](Preview/AdminSubmission.png) | 결과물 제출 |
| ![결과 검토](Preview/AdminReviewResults.png) | 결과물 검토(승인·반려) |
| ![결과 이력](Preview/Results.png) | 결과물 이력 |
| ![공지 작성](Preview/NoticeEdit.png) | 공지 작성 |
| ![연차 결정](Preview/LeaveDecision.png) | 연차 승인·반려 |

---

## ⚙️ 주요 기능

### 공통 서버·인증

| 기능 | 설명 |
|------|------|
| **로그인·역할** | 직원/관리자 역할별 진입, 접속 만료·폐기 |
| **사용자 관리** | 계정 생성, 비밀번호 변경·초기화 |
| **공통 쓰기 지원** | 요청 키 서명, 성공 결과 보관으로 중복 저장 방지, 응답 유실 시 결과 확인 후 복구 |
| **감사 이력** | 공통 응답·오류·트랜잭션과 변경 이력 저장 |

### 업무·상태·마감

| 기능 | 설명 |
|------|------|
| **업무 조회** | 내 업무·관리 업무 목록/상세, 전체·5개 상태 필터, 취소 포함 조회 |
| **업무 등록** | 담당자·관리자(등록자 자동 포함)·검토자·마감일 지정, 첨부 업로드 |
| **수락·재작업** | 진행전 → 진행중 수락, 반려완료 → 재작업 시작 |
| **수정·재배정** | 진행전 업무 수정, 담당자 재배정, 관리자 변경 |
| **취소·마감 연장** | 요청 → 확인 → 실행, 연장 요청함 |
| **마감 알림** | 마감 사건 기록과 알림함 |

### 결과물·검토

| 기능 | 설명 |
|------|------|
| **결과 제출** | 진행중 업무의 결과물과 파일 제출, 제출 회차 관리 |
| **검토** | 지정 검토자의 승인·반려, 별도 검토 요청 |
| **이력** | 제출·검토 이력 조회, 파일 해시 검증 다운로드 |

### 공지·채팅·근태

| 기능 | 설명 |
|------|------|
| **공지** | 대상 부서·고정·정렬·첨부, 중요 공지 팝업 |
| **채팅** | 채팅방 생성, DB 저장, 자동 수신, 첨부 |
| **지문 재석 확인** | 라즈베리파이 지문 센서로 근무 중 본인 확인 (11~12시 오후 업무 전 1회) |
| **자리 비움 확인** | 웹캠 손 검출·화면 움직임·조도 변화가 30초간 없으면 자리 비움 표시 |
| **연차** | 연도별 달력·직원별 지급량, 신청 → 지정 관리자 승인/반려 → 잔여일 차감 |

---

## 🔄 시스템 구성 및 데이터 흐름

```text
WinForms 데스크톱 (LoginForm → MainForm → 기능별 UserControl)      웹 브라우저
                │  HTTP (/api/v1/...)                               │  /login, /tasks ...
                └────────────────────┬──────────────────────────────┘
                                     ↓
                       RemoteWork.Server (Flask + Waitress)
                       ├─ 인증·사용자·공통 쓰기·감사
                       ├─ 업무·마감·결과물·공지·채팅·연차
                                     ↓ SQLAlchemy / PyMySQL
                                  MySQL (데모: SQLite)

Raspberry Pi (지문 센서·OLED) ──HTTP──▶ 근무 상태·재석 확인
Windows 웹캠 손 검출(Python) ──▶ WinForms 활동 상태 확인 창
```

### 업무 상태 흐름

```text
진행전 ─수락→ 진행중 ─결과 제출→ 제출완료 ─승인→ 완료
                                      └─반려→ 반려완료 ─재작업 시작→ 진행중
(진행 중 어느 단계든) 취소 요청 → 확인 → 취소 / 마감 연장 요청 → 승인 → 기한 변경
```

### 주요 구현 방식

- **서버 최종 검사**: 화면에서 확인한 값과 별개로 서버가 현재 로그인·권한·업무 버전·상태·날짜를 다시 검사한 뒤 저장합니다.
- **중복 없는 쓰기**: 요청마다 서명된 키를 붙이고 성공 결과를 보관해, 응답이 유실돼도 같은 요청을 두 번 저장하지 않습니다.
- **기능별 폴더 분리**: WinForms는 `Features/<기능>`, 서버는 `remotework/features/<기능>`으로 나눠 담당자별로 개발합니다.
- **기능 플래그**: 미확정 기능은 환경 변수로 명시 활성화할 때만 동작하고, 기본 실행은 확정 기능만 사용합니다.
- **SQL 마이그레이션 문서화**: `migrations/`에 번호별 SQL과 적용 설명을 함께 둡니다.

---

## 📁 프로젝트 구조

```text
remote-work-system/
├── RemoteWork.sln                  # Visual Studio 솔루션
├── RemoteWork.WinForms/            # C# WinForms 클라이언트 (.NET 8)
│   ├── Shell/                      # 로그인, 메인 창, 사용자 관리
│   ├── Features/                   # Tasks, Results, Collaboration, Attendance, DeadlineAlerts
│   └── Infrastructure/             # API 클라이언트, 공통 서비스, 연결 설정
├── RemoteWork.Server/              # Python 서버 (Flask)
│   ├── remotework/                 # 인증·API·웹, features/(tasks, notices, chat, identity ...)
│   ├── migrations/                 # 번호별 MySQL 스키마 변경
│   ├── tests/                      # pytest 테스트
│   └── run.py
├── Devices/RaspberryPi/            # 지문 센서·OLED·조도 장치 프로그램
├── Tools/                          # HandPresence(웹캠 손 검출), DeviceCheck, LeavePreview ...
├── Tests/                          # C# 기능별 검사 프로젝트
├── docs/                           # 기능별 API·설정·검증 문서
├── Preview/                        # 화면 캡처
├── Start-Demo.cmd / Start-MySQL.cmd / Start-Server.ps1
└── RemoteWork.Server/.env.example  # 서버 환경 변수 예시
```

## 🛠️ 기술 스택

| 분류 | 기술 |
|------|------|
| **개발 언어** | C#, Python |
| **클라이언트** | .NET 8 Windows Forms |
| **서버** | Flask 3, Waitress, Jinja2 웹 화면 |
| **DB** | MySQL (SQLAlchemy 2, PyMySQL), 데모용 SQLite |
| **장치** | Raspberry Pi, 지문 센서, SH1106 OLED, Arduino Mega(조도) |
| **영상** | MediaPipe 손 검출, OpenCV |
| **테스트** | pytest, C# 검사 프로젝트 |
| **협업** | GitHub 브랜치(alpha·LOG·PR·DOCX)와 PR 검토 |

---

## 🔧 환경 설정 및 실행

1. Windows에 .NET 8 SDK와 Visual Studio, Python 3.11 이상을 준비합니다.
2. 프로젝트 루트에서 `Start-Demo.cmd`를 실행합니다. 첫 실행 시 서버 패키지를 설치하고 SQLite 데모 DB와 테스트 계정(`admin1`, `staff1`, `staff2`)을 만들며, 무작위 비밀번호를 서버 창에 표시합니다.
3. 서버 창을 열어 둔 채 `RemoteWork.sln`을 열고 `RemoteWork.WinForms`를 시작합니다.
   ```powershell
   dotnet run --project .\RemoteWork.WinForms\RemoteWork.WinForms.csproj
   ```
4. 웹은 `http://127.0.0.1:5000/login`에서 같은 계정으로 로그인합니다.

**MySQL로 실행**

1. 전용 DB와 계정을 만들고 `RemoteWork.Server/.env.example`을 `.env`로 복사해 `MYSQL_*`, `SECRET_KEY`를 입력합니다 (`.env`는 Git에 올리지 않습니다).
2. `.\Start-Server.ps1 -Initialize`로 공통 테이블을 만든 뒤 `Start-MySQL.cmd`로 실행합니다.

자세한 내용은 [`docs/SETUP.md`](docs/SETUP.md)를 참고합니다.

## 🚀 향후 개선 사항

- 공유 서버와 두 PC 환경에서 전체 기능 통합 검증
- 실물 지문 장치·기존 회원 매핑과 운영 서버 활성화
- 데모용 SQLite 구성 제거 후 MySQL로 일원화
- 기능 플래그로 나뉜 개발 기능의 정식 마이그레이션·배포 절차 정리
- 업무 마감 알림의 모바일/메일 알림 연동

## 👤 개발 정보

| 항목 | 내용 |
|------|------|
| **구분** | 2차 팀 프로젝트 |
| **개발 기간** | 2026.10.16 ~ 2026.10.28 |
| **개발 인원** | 5명 |
| **담당 역할** | **4번 — 공지·채팅**<br>**주기 조회 기반 채팅 및 협업 요청 알림**<br>· Flask API·SQLAlchemy로 대화방·참여자·메시지를 MySQL에 저장, 참여자별 숨김 시각 기록<br>· WinForms Timer 1초 주기 자동 수신, 방 전환 시 `CancellationToken`으로 이전 요청 취소해 오래된 응답 차단<br>· 협업 요청 검증·비동기 전송, 30초마다 받은·보낸 요청 조회 후 새 요청·승인·거절 알림<br>**중복 없는 공지사항·마감 알림 처리**<br>· 요청 ID(UUID)와 Idempotency-Key 고정, 응답 유실 시 저장 결과 확인 후에만 재전송<br>· 고정 공지 우선 정렬, 15초마다 중요 공지 조회, 사용자별 확인 기록으로 재표시 방지<br>· 서버 시각 기준 마감 전날 오전 9시부터 본인 업무 마감 알림, 확인 결과 DB 저장 |
