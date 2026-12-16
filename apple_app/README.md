# Quant Trade Agent — 애플 앱 (SwiftUI)

대시보드 API(`docs/API_V6.md`)를 쓰는 iPhone(iOS 18+)·Mac(macOS 15+) 앱입니다. 모의투자 명령만 있고, 실전 주문·청산·정지 해제는 없습니다.

## 준비
- 서버(대시보드)가 켜져 있어야 하고, 관리자 계정이 있어야 합니다.
- 기본 주소는 `http://127.0.0.1:8501` 입니다. iPhone 에서는 `https://quant-trade-agent.<테일넷>.ts.net`(`data/dashboard_hosts.txt`) 로 바꿉니다. 로그인 화면의 "서버 주소 설정"에서 바꿉니다. https 만 되며, http 는 `127.0.0.1` 만 됩니다.
- iPhone 은 Tailscale 앱을 설치하고 같은 tailnet 에 연결해야 합니다.
- 비밀번호는 저장하지 않습니다. 로그인 상태는 서버 쿠키로 유지됩니다(무활동 12시간 / 최대 24시간).

## Mac 에서 실행 (Command Line Tools 만으로 가능)
```bash
cd apple_app/QuantTradeAgent
swift run --scratch-path /tmp/qta_swift_build
```
빌드 산출물이 Google Drive 에 동기화되지 않도록 `--scratch-path` 를 저장소 밖으로 둡니다.

## Xcode 로 열기
`Package.swift` 를 Xcode 에서 열면 코드를 보고 "My Mac" 으로 실행할 수 있습니다. 패키지의 실행 파일은 앱 번들이 아니라서 **iPhone 에는 설치할 수 없습니다.**

## iPhone 에 설치 (Xcode 필요)
1. App Store 에서 Xcode 를 설치합니다.
2. File > New > Project > Multiplatform > **App**, 이름 `QuantTradeAgent` (Testing System 은 None).
3. 새로 생긴 `ContentView.swift` 와 `QuantTradeAgentApp.swift` 를 삭제합니다.
4. `apple_app/QuantTradeAgent/Sources/QuantTradeAgent` 폴더를 프로젝트 탐색기로 끌어다 놓고 앱 타깃에 추가합니다.
5. 타깃 > Build Settings:
   - Swift Language Version = **Swift 6**
   - Default Actor Isolation = **nonisolated** (MainActor 로 두면 컴파일 오류가 날 수 있습니다)
6. 타깃 > General > Minimum Deployments: iOS 18.0, macOS 15.0.
7. 타깃 > Signing & Capabilities: "Automatically manage signing" 켜기, Team 에 본인 Apple ID, Bundle Identifier 는 고유한 값. Mac 으로도 실행하면 App Sandbox 의 **Outgoing Connections (Client)** 를 켭니다.
8. iPhone 을 케이블로 연결하고 iPhone 의 설정 > 개인정보 보호 및 보안 > **개발자 모드**를 켭니다.
9. 실행 대상에서 iPhone 을 고르고 ⌘R. 처음에는 iPhone 설정 > 일반 > VPN 및 기기 관리에서 개발자를 신뢰해야 할 수 있습니다.

무료 Apple ID 로 서명한 앱은 7일 뒤 만료되어 다시 설치해야 합니다.

## 확인한 범위
macOS 에서 `swift build` 만 확인했습니다. iOS 빌드와 화면 동작은 확인하지 않았습니다.
