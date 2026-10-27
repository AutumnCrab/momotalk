# 신규 학생 추가: 이름 지정·검토·승인형 파이프라인

현재 이 배포본은 기존 19명, 세미나 4명, 티파티 3명, 합계 26명을 등록한 상태다. 아래 절차는 **앞으로 다른 학생을 명시적으로 추가할 때** 사용한다. 이미 포함된 학생을 다시 등록하지 않는다. 명단에 없는 JSON을 폴더에 넣는 것만으로 자동 등록하지 않는다.

## 1. 조사 요청 준비 — API 호출이나 등록 없음
사용자가 이름을 지정한 후 프로젝트 루트에서 실행한다. 자료는 `.txt`, `.md`, 구조화 `.json`을 지원한다. `<이름>`과 `<student_key>`는 실제 요청 이름과 영문 소문자 ID로 바꾼다.

```powershell
python add_student.py prepare --name "<이름>" --key <student_key> --source source.md --out review/<student_key>
```

자료가 없으면 `--source`를 생략할 수 있고, 출처 URL은 `--url "https://..."`로 전달한다. prepare 자체는 URL을 가져오거나 인격을 생성하지 않는다. 기존 key/이름, production 폴더로의 출력, 기존 검토 폴더 덮어쓰기는 차단한다.

## 2. 생성 — 선택 사항, 실제 API는 별도 동의
이 단계만 Gemini API를 이용한다. 자료 전송과 사용 요금이 발생할 수 있다. 앱 config.json의 키나 모델을 자동 사용·변경하지 않는다.

```powershell
$env:GEMINI_API_KEY = "본인 API 키"
python add_student.py generate review/<student_key>/request.json --model "사용할 Gemini 모델 ID" --allow-api
```

자료가 없으면 검색 도구를 사용하는 경로로 조사한다. URL은 조사 힌트이며 그 페이지를 직접 읽었다는 보장이 아니다. 접근 차단을 우회하지 않는다. 출처가 반환되지 않으면 중단하므로 확인한 텍스트를 제공해야 한다. 검색 요약을 공식 직접 대사로 표시하지 않는다. 실제 API 호출은 이번 작업 환경에서 검증하지 않았다.

**ChatGPT에서 ZIP과 지침을 읽고 조사·작성한 draft도 사용 가능하다.** 이 경우 generate를 실행할 필요가 없다. 세미나 4명과 티파티 3명은 웹 조사와 검토한 초안을 사용한 오프라인 build/register 경로로 처리했으며 별도의 Gemini 생성 호출은 하지 않았다.

## 3. 학생별 후보 생성
직접 검토한 초안을 build에 전달한다.

```powershell
python add_student.py build review/<student_key>/request.json reviewed_draft.json
python add_student.py validate review/<student_key>/candidate.json
```

초안은 `student`, `ui`, `identity`, `group`, `evidence`, `annual_event_candidates`, `review_notes`로 구성한다. identity에는 원문 이름/학원/동아리/역할을, evidence에는 성격·말투·선생 관계·생활 설계의 근거를 기록한다. 공식 근거(canon), 해석(inferred), 생활 설계(simulation)를 구분한다. 생성한 시간표를 공식 설정으로 표기하거나 이를 다시 성격의 근거로 사용하는 순환 추론을 막는다.

build는 S 수면 구간을 기준으로 awake를 계산한다. 기존 학생의 awake를 재생성하지 않는다. 결과는 candidate.json, validation.json, REVIEW.md이며 자동 등록되지 않는다. ui.schedule은 빈 배열로 두고 activity 기반 선톡을 사용한다. profile_img는 비우거나 프로젝트 안에 실제 존재하는 이미지 경로를 지정한다.

## 4. 한 학생 승인·등록
앱을 종료하고 후보를 검토한다. 정확한 요청 이름과 후보의 SHA-256을 모두 지정한다.

```powershell
python add_student.py register review/<student_key>/candidate.json --approve-name "<이름>" --review-sha256 "REVIEW.md의 해시"
```

등록 대상은 `prompts/<key>.json`, `data/dialogues.json`, `data/student_groups.json`이다. 기존 파일은 student_backups 아래에 백업한다. 완료 후 앱을 다시 시작한다. 이미 등록된 학생을 덮어쓰는 수정 도구로 사용하지 않는다.

## 5. 서로 관계가 있는 여러 학생을 한 번에 추가
한 학생씩 등록하면 아직 등록하지 않은 동료의 `with`가 유효하지 않을 수 있다. 이때 새 `add_students.py`를 사용한다. 요청에 없는 이름까지 자동으로 찾아서 추가하는 기능은 아니다.

각 학생의 request와 draft를 **서로 다른 검토 하위 폴더**에 준비한다. 상위 폴더의 `batch_spec.json`에 다음 구조를 작성한다. 경로는 spec 파일 기준이며 검토 폴더 밖으로 나갈 수 없다.

```json
{
  "students": [
    {"request": "student_a/request.json", "draft": "student_a/draft.json"},
    {"request": "student_b/request.json", "draft": "student_b/draft.json"}
  ]
}
```

```powershell
python add_students.py build review/my_batch/batch_spec.json
python add_students.py validate review/my_batch/batch_manifest.json
```

검증은 **현재 등록 학생 + 이 배치에서 명시한 학생**만 참조할 수 있도록 한다. build는 후보와 `batch_manifest.json`, `batch_validation.json`을 만들 뿐 앱에는 등록하지 않는다. 후보 네 개 등의 개별 파일 해시를 manifest로 묶는다. 같은 이름·키, 후보 변조, 임의 경로, 누락된 근거, 미지정 동료를 차단한다.

후보별 REVIEW.md와 실제 JSON을 확인한 뒤, **manifest 자체의 SHA-256**과 요청한 전체 이름을 지정한다. 개인 후보 해시를 배치 승인 해시에 대신 넣지 않는다.

```powershell
(Get-FileHash review/my_batch/batch_manifest.json -Algorithm SHA256).Hash.ToLower()
python add_students.py register review/my_batch/batch_manifest.json --approve-name "첫 번째 학생의 정확한 요청 이름" --approve-name "두 번째 학생의 정확한 요청 이름" --review-sha256 "manifest의 소문자 SHA-256"
```

전원 승인 목록에 누락·추가 이름이 있으면 중단한다. 후보 파일을 수정하면 manifest를 다시 만들어 재검토해야 한다. 다른 프로젝트를 지정할 때는 전역 옵션을 하위 명령보다 먼저 쓴다: `python add_students.py --project "프로젝트 경로" validate "manifest 경로"`.

배치 등록은 기존 단일 등록과 같은 잠금 폴더를 사용한다. 일반적인 중간 쓰기 실패는 생성한 네 명 등의 파일·명단·그룹을 이전 상태로 복구한다. 여러 파일 전체가 전원 차단에도 원자적으로 바뀌는 파일시스템 트랜잭션은 아니다. 정전·강제 종료·복구 중 재실패 때는 백업 journal과 previously_absent 목록을 확인해 복원해야 한다. 잠금이 남았다고 무조건 지우지 말고 실행 중인 작업부터 확인한다.

이 배포의 `student_review/seminar_20260923`와 `student_review/teaparty_20260923`는 완료된 작업의 검토 기록이다. 이미 등록한 현재 프로젝트에서 해당 manifest의 validate/register를 다시 실행하면 **중복 학생 오류가 나는 것이 정상**이다. 설치 후 상태 검사는 validate_personas.py로 한다.

## 6. 생활·동행·연간 사건 검토
원작 정보가 곧 공식 시간표는 아니다. 수업·업무·휴식·식사·이동·수면을 균형 있게 설계하고 요일별 반복을 줄인다. 장소 명칭은 가능한 한 기존 data/places.json을 재사용하고 새 장소는 먼저 등록·검토한다.

`with`는 실제 같은 장소에 있는 동료 ID 목록이다. 서로의 같은 시간 장소·수면·이동도 확인한다. 원격 통화나 메시지는 `remote_with`로 따로 적고 text에도 원격임을 쓴다. 실제 place는 통화 상대의 장소로 바꾸지 않는다. 동일 상대가 with와 remote_with에 동시에 들어가거나, 등록/요청되지 않은 ID가 들어가면 오류다. remote_with는 통화 장면을 구분하는 데이터이지 원격 동료의 대화를 자동 생성하는 통화 엔진은 아니다.

annual_event_candidates는 제안일 뿐 자동 활성화하지 않는다. 사용자 승인 뒤 기존 data/events 구조에 맞춰 참가자 일정·awake_override·메시지 창을 모두 검증해야 한다. 같은 학생의 동시 사건 충돌은 현재 파일명 정렬상 첫 사건을 택하는 기존 동작이다. 기존 활성 사건 4개는 유지한다.

## 7. 검증 범위
```powershell
python run_offline_tests.py
python validate_personas.py
python check_schedule.py
```

prepare/build/validate/register 및 오프라인 검증은 표준 라이브러리를 사용한다. generate만 기존 requirements의 google-genai와 사용 가능한 모델을 필요로 한다. 회귀 테스트는 임시 폴더에서 등록 성공·실패·되돌리기를 검사하며, 테스트용 학생을 실제 앱 명단에 추가하지 않는다.

자동 검증은 스키마·수면·참조·등록 안전장치를 검사한다. 원작 사실의 진위, 한국어 말투의 완성도, 실제 모델이 캐릭터답게 답하는지는 사람의 자료 대조와 실사용 검토가 필요하다.
