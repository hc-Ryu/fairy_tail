#!/usr/bin/env python3
"""
OpenAI CLI with robust timeout handling and adaptive retry.

Usage:
  echo "prompt" | openai-cli [--model MODEL] [--reasoning LEVEL]
  openai-cli "prompt" [--model MODEL] [--reasoning LEVEL]
  openai-cli --prompt "prompt" [--model MODEL] [--reasoning LEVEL]

Models: luna (default), sol
Reasoning: low, medium (default), high (reasoning models only)

Examples:
  echo "2+2는?" | openai-cli
  echo "복잡한 수학" | openai-cli --model sol --reasoning high
  openai-cli "간단한 질문" --model luna
  openai-cli --prompt "간단한 질문" --model luna
"""

import argparse
import os
import random
import sys
import time

# Fix Windows cp949 encoding issue
if sys.platform == "win32" and hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

try:
    import httpx
    from openai import OpenAI
except ImportError:
    sys.stderr.write("Error: openai 패키지가 설치되지 않았습니다.\n")
    sys.stderr.write("설치: pip install openai\n")
    sys.exit(1)

# API 키 (main()에서 검증)
api_key = os.environ.get("OPENAI_API_KEY")

# 모델 매핑 (2026년 10월 기준)
MODEL_MAP = {
    "luna": "gpt-6-luna",
    "sol": "gpt-6.2-sol",
    "astra": "gpt-6.2-astra",
}

# Reasoning Effort를 지원하는 모델
REASONING_MODELS = ["luna", "sol", "astra"]

# 모델별 타임아웃 설정 (초)
TIMEOUT_CONFIG = {
    ("luna", "low"): 60,
    ("luna", "medium"): 90,
    ("luna", "high"): 120,
    ("sol", "low"): 120,
    ("sol", "medium"): 180,
    ("sol", "high"): 300,
    ("astra", "low"): 180,
    ("astra", "medium"): 300,
    ("astra", "high"): 420,
}

# Reasoning 레벨 (다운그레이드용)
REASONING_LEVELS = ["high", "medium", "low"]


def create_client(timeout_sec: int) -> OpenAI:
    """Create OpenAI client with timeout."""
    return OpenAI(api_key=api_key.strip(), timeout=httpx.Timeout(timeout_sec, connect=10.0))


def generate_with_retry(
    model: str,
    prompt: str,
    reasoning: str,
    timeout: int,
    max_retries: int = 3,
    adaptive: bool = True,
) -> str:
    """Generate content with adaptive retry on timeout."""

    current_reasoning = reasoning
    current_idx = (
        REASONING_LEVELS.index(current_reasoning) if current_reasoning in REASONING_LEVELS else 1
    )

    for attempt in range(max_retries):
        try:
            # Calculate timeout for current config
            # Explicit --timeout wins; otherwise use the per-model/level table
            actual_timeout = (
                timeout if timeout is not None
                else TIMEOUT_CONFIG.get((model, current_reasoning), 120)
            )
            client = create_client(actual_timeout)

            # Build request params
            model_name = MODEL_MAP[model]
            request_params = {
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
            }

            # Add reasoning_effort for reasoning models
            if model in REASONING_MODELS:
                request_params["reasoning_effort"] = current_reasoning

            # Generate response
            response = client.chat.completions.create(**request_params)

            if response.choices and response.choices[0].message.content:
                return response.choices[0].message.content
            else:
                raise Exception("Empty response")

        except Exception as e:
            error_str = str(e).lower()
            error_type = type(e).__name__

            # Check for retryable errors
            is_timeout = any(x in error_str for x in ["timeout", "timed out", "deadline"])
            is_rate_limit = any(x in error_str for x in ["429", "rate", "quota"])
            is_overloaded = any(x in error_str for x in ["503", "overloaded", "unavailable", "502"])

            if is_timeout or is_overloaded:
                if (
                    adaptive
                    and model in REASONING_MODELS
                    and current_idx < len(REASONING_LEVELS) - 1
                ):
                    # Downgrade reasoning level
                    current_idx += 1
                    current_reasoning = REASONING_LEVELS[current_idx]
                    print(
                        f"[Retry {attempt + 1}/{max_retries}] Timeout - downgrading reasoning to '{current_reasoning}'",
                        file=sys.stderr,
                    )
                else:
                    print(
                        f"[Retry {attempt + 1}/{max_retries}] {error_type}: Retrying...",
                        file=sys.stderr,
                    )

                # Exponential backoff with jitter
                wait_time = (2**attempt) + random.random()
                time.sleep(wait_time)
                continue

            elif is_rate_limit:
                wait_time = (2 ** (attempt + 2)) + random.random()
                print(
                    f"[Retry {attempt + 1}/{max_retries}] Rate limited - waiting {wait_time:.1f}s",
                    file=sys.stderr,
                )
                time.sleep(wait_time)
                continue
            else:
                # Non-retryable error
                print(f"Error: {error_type}: {e}", file=sys.stderr)
                sys.exit(1)

    print(f"Error: Max retries ({max_retries}) exceeded", file=sys.stderr)
    sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="OpenAI CLI with dynamic model selection",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Models:
  luna    - GPT-6 Luna, 경제적 범용 (기본값, $0.10/$0.50 per 1M)
  sol     - GPT-6.1 Sol, 고급 추론 ($2/$10 per 1M)

Reasoning Levels (reasoning models only):
  low     - 속도 우선, 경제적
  medium  - 균형 (기본값)
  high    - 최대 추론 깊이
        """,
    )
    parser.add_argument(
        "positional_prompt",
        nargs="?",
        default=None,
        metavar="prompt",
        help="프롬프트 (positional argument)",
    )
    parser.add_argument(
        "--prompt", "-p", default=None, help="프롬프트 (--prompt 옵션으로도 전달 가능)"
    )
    parser.add_argument(
        "--model",
        "-m",
        choices=list(MODEL_MAP),
        default="luna",
        help="사용할 모델 (기본값: luna)",
    )
    parser.add_argument(
        "--reasoning",
        "-r",
        choices=["low", "medium", "high"],
        default="medium",
        help="Reasoning 레벨 - reasoning 모델 전용 (기본값: medium)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="타임아웃(초) - 미지정 시 모델/레벨에 따라 자동 설정",
    )
    parser.add_argument("--retries", type=int, default=3, help="최대 재시도 횟수 (기본값: 3)")
    parser.add_argument(
        "--no-adaptive",
        action="store_true",
        help="적응형 재시도 비활성화 (reasoning 레벨 다운그레이드 안함)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="상세 출력")

    args, remaining = parser.parse_known_args()

    # 프롬프트 가져오기 (우선순위: stdin > --prompt > positional > remaining)
    prompt = None

    # stdin에서 읽기 시도 (TTY가 아닐 때만)
    if not sys.stdin.isatty():
        stdin_content = sys.stdin.read().strip()
        if stdin_content:
            prompt = stdin_content

    # stdin에 내용이 없으면 명령줄 인자 사용
    if not prompt:
        if args.prompt:
            prompt = args.prompt
        elif args.positional_prompt:
            prompt = args.positional_prompt
        elif remaining:
            prompt = " ".join(remaining)

    if not prompt:
        sys.stderr.write(
            "Usage: openai-cli 'prompt' [--model luna|sol] [--reasoning low|medium|high]\n"
        )
        sys.stderr.write("       openai-cli --prompt 'prompt' [options]\n")
        sys.stderr.write("       echo 'prompt' | openai-cli [options]\n")
        sys.exit(1)

    if not prompt:
        sys.stderr.write("Error: 프롬프트가 비어있습니다.\n")
        sys.exit(1)

    # API 키 검증 (이 시점에서만 필요)
    if not api_key:
        sys.stderr.write("Error: OPENAI_API_KEY 환경 변수가 설정되지 않았습니다.\n")
        sys.exit(1)

    if args.verbose:
        print(f"Model: {MODEL_MAP[args.model]}", file=sys.stderr)
        print(f"Reasoning: {args.reasoning}", file=sys.stderr)
        print(
            f"Timeout: {args.timeout if args.timeout is not None else TIMEOUT_CONFIG.get((args.model, args.reasoning), 120)}s",
            file=sys.stderr,
        )

    # Generate with retry
    response = generate_with_retry(
        model=args.model,
        prompt=prompt,
        reasoning=args.reasoning,
        timeout=args.timeout,
        max_retries=args.retries,
        adaptive=not args.no_adaptive,
    )

    print(response)


if __name__ == "__main__":
    main()
