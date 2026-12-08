# 티파티 3명 검토·등록 이력

미소노 미카 / 유리조노 세이아 / 키리후지 나기사만 명시적으로 등록했습니다. 사용자 입력 '유라조노'는 동일 인물의 표기 정규화로 처리했으며 별도 인물을 생성하지 않았습니다.

sources.json과 학생별 source_audit.json은 확인한 범위·한계·직접발화/독백/설명 구분을 기록합니다. 원문 전체가 아니라 분석 메모이며 문구는 직접 인용이 아닙니다. 정체성은 source 기반, 반응 규칙과 예시는 inferred, activity/awake는 simulation입니다.

request/draft → build → 후보와 batch_manifest 해시 확인 → 정확한 세 이름으로 register를 실행했습니다. 별도 Gemini 생성 호출은 없습니다. 등록은 이 작업의 로컬 프로젝트에 대한 파일 변경이며 사용자 PC에 원격 설치한 것이 아닙니다.

candidate의 pending_human_review와 manifest의 pending_review는 build 시점의 스냅샷으로 보존했습니다. 최종 등록 여부는 registration_result.json과 실제 prompts를 기준으로 봅니다. 이후 candidate나 manifest를 바꾸면 등록 기록의 해시와 달라집니다.

이미 등록된 프로젝트에서 이 manifest를 다시 validate/register하면 중복 학생 오류가 나는 것이 정상입니다. 설치 후 검사는 python validate_personas.py 및 python run_offline_tests.py를 사용합니다.

registration_result의 backup 경로는 모델 작업 디렉터리에 있었던 백업 위치로 ZIP에 포함하지 않습니다. 사용자 설치 폴더는 압축 해제 전에 직접 백업해야 합니다. 자동 검증 통과가 독립적인 인간의 원작 진위 확인이나 실제 대화 품질 평가를 뜻하지 않습니다.
