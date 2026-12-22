# 리뷰 성적 집계 명령 설계

2026-12-23 사용자 승인. 구현은 `scripts/review_scorecard.py`, 테스트는 `tests/test_review_scorecard.py`다.

## 목적

관리형 리뷰어(Claude·Gemini·OpenCode)가 계속 실패하거나 결함을 놓치는 것을 일찍 찾는다. 2026-12에는
OpenCode와 automation의 Gemini가 매번 실패했는데 손으로 세기 전까지 드러나지 않았다. #253의 재집계에도 쓴다.

## 하는 일

`python3 scripts/review_scorecard.py --since YYYY-MM-DD`가 fleet 저장소와 automation의 리뷰 실행을 읽어
리뷰어별·저장소별 표를 출력한다. `--json PATH`를 주면 실행 한 건씩의 기록을 저장한다. GitHub에는 쓰지 않는다.

- **결과와 사유:** `review-outcome` notice. 실행 한 건은 가장 최근 시도로 한 번 센다. notice가 없으면 확인 불가다.
  caller 조건 때문에 리뷰 job을 부르지 않은 실행은 건너뜀으로 센다.
- **지적 있음:** 그 실행이 남긴 sticky 본문(편집 이력 포함). 구조화 리뷰는 `accepted_count`, 자유 형식은
  본문이 `No issues found.`인지로 판정한다. 자유 형식의 지적 개수는 세지 않는다.
  OpenCode는 지적을 판정하지 않는다.
- **비용:** 완료된 Claude 리뷰의 job 로그에 있는 `total_cost_usd`. Gemini는 로그에 사용량이 없다.
- **Codex 비교:** 같은 커밋에 달린 Codex 인라인 지적 또는 지적 없음 댓글. `경로:줄`로 같은 파일을
  가리킨 것은 후보일 뿐이고, 같은 결함인지는 사람이 판단한다.

## 하지 않는 일

- 자동 실행, 알림, 리뷰어 설정 변경, 모델 순위 매기기.
- Claude 롤아웃 fallback(`claude.yml`의 `issue_comment` 실행) 집계.

## 제약

- 읽지 못한 값은 0이나 "없음"으로 치지 않고 확인 불가로 센다. 하나라도 있으면 표를 출력하고 종료코드 1이다.
- 로그 보관 기간(측정한 5개 저장소는 90일)이 지난 비용은 확인 불가다.
- notice는 진단 정보다. 포크에서 온 실행은 제외한다(`docs/workflows/contracts.md`의 Review outcome annotation).
- 릴리스 인벤토리 밖의 파일이라 새 태그나 소비자 배포가 필요 없다.

## 검토한 방식

| 방식 | 장단점 |
|---|---|
| **A. 필요할 때 실행하는 명령 (선택)** | 배포 없이 지난 기록도 집계한다. 직접 실행해야 한다. |
| B. 매주 자동 실행 | 실패를 알아서 알린다. 여러 저장소를 읽을 토큰을 따로 관리해야 한다. A를 그대로 부를 수 있다. |
| C. 리뷰할 때마다 기록 | 가장 정확하다. 새 릴리스와 16곳 배포가 필요하고 지난 기록이 없다. |
