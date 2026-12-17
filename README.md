# Algorithm Class Workspace

이 워크스페이스는 알고리즘 수업 및 실습을 위한 공통 작업 공간입니다.
루트의 `algorithm-class-env` 가상환경을 모든 하위 개별 프로젝트(문제 풀이, 주차별 과제 등)가 공유하여 사용합니다.

---

## 📁 디렉터리 구조 예시

```text
antialgo/
├── .vscode/
│   └── settings.json        # 하위 프로젝트 공통 Python 인터프리터 경로 설정
├── algorithm-class-env/     # 공통 가상환경 (git 미포함)
├── examples/
│   └── google_drive_example.py  # 구글 드라이브 API 연동 템플릿
├── requirements.txt         # 공통 라이브러리 목록 (pytest, numpy, matplotlib, google-api 등)
├── setup_env.sh             # 가상환경 생성 및 패키지 설치 스크립트
├── .gitignore
│
├── week01/                  # [하위 프로젝트 예시 1]
│   └── solution.py
├── week02/                  # [하위 프로젝트 예시 2]
│   └── solution.py
└── leetcode/                # [하위 프로젝트 예시 3]
    └── two_sum.py
```

---

## 🚀 가상환경 사용 방법

### 1. 가상환경 생성 및 패키지 설치
루트 디렉터리에서 다음 스크립트를 실행합니다:
```bash
./setup_env.sh
```
또는 직접 수동으로 생성:
```bash
python3 -m venv algorithm-class-env
source algorithm-class-env/bin/activate
pip install -r requirements.txt
```

### 2. 하위 프로젝트에서 가상환경 활용
- **에디터(Antigravity / VS Code)**: `.vscode/settings.json`에 의해 하위 폴더의 어떤 파이썬 파일을 열더라도 자동으로 `algorithm-class-env` 인터프리터가 선택됩니다.
- **터미널 실행**:
  ```bash
  # 루트 디렉터리에서
  source algorithm-class-env/bin/activate

  # 또는 하위 디렉터리(예: week01)에서
  source ../algorithm-class-env/bin/activate
  python solution.py
  ```

---

## ☁️ 구글 드라이브 동기화 폴더 사용 시 주의사항

1. **가상환경 폴더(`algorithm-class-env/`) 동기화 제외**:
   - 가상환경 내부의 실행 파일은 심볼릭 링크로 구성되어 있으므로, 구글 드라이브 동기화 시 링크가 깨지거나 파일 락(Lock) 충돌이 날 수 있습니다.
   - `.gitignore`에 가상환경 및 API 인증 파일(`credentials.json`, `token.json`)이 이미 제외 처리되어 있습니다.
   - 다른 기기에서 구글 드라이브로 소스 코드를 불러와 작업할 때는 `./setup_env.sh`를 한 번 실행하여 해당 기기의 로컬 환경에 가상환경을 생성하는 방식을 권장합니다.
