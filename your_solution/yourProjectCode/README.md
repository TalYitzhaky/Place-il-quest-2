# איך מריצים

מתוך `your_solution/yourProjectCode` משתמשים ב־Python 3.9 ומעלה ללא חבילות נוספות.
מתקינים Ollama, מפעילים את השירות המקומי ומריצים `ollama pull qwen2.5:14b`.
מריצים `python run_single_agent.py --scenario s2` ואז `python run_single_agent.py --scenario s3`.
לבדיקות מקומיות עם תשובות מדומות מריצים `python -m unittest -v`.

## Configuration

Ollama listens on 127.0.0.1 port 11434. Start it with `ollama serve` if needed. Use a model supporting a 32768-token context. To select a different model, copy .env.example to .env here and set LLM_MODEL. Environment variables override simple KEY=value lines. Keep keys only in the ignored .env or process environment.

To send the supplied data to OpenAI instead, set LLM_PROVIDER=openai, LLM_MODEL=gpt-4o-mini and OPENAI_API_KEY. This requires network access and may incur charges.

The CLI accepts s1 through s4. Exit code 1 indicates an execution error, 2 indicates reported validation failures and 0 means automated checks found no failures. See [experiment notes](../stage1-single-agent/README.md).
