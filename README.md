# Trip Quest — תכנון טיול קבוצתי

מערכת Python ו־LangGraph עם מתאם וארבעה מומחים לתקציב, מסמכים, נגישות ומסלול. עובדות הנסיעה מגיעות מקובצי האתגר בלבד. ההרצות המצורפות השתמשו ב־Ollama עם `qwen2.5:7b`.

[שלב 1](your_solution/stage1-single-agent/README.md) · [תכנון הצוות](your_solution/stage2-team-design/roles.md) · [המומחים](your_solution/stage3-agents/README.md) · [המתאם](your_solution/stage4-travel-agent/travel-agent.md) · [השוואת תוצאות](your_solution/stage4-travel-agent/evaluation.md) · [קובצי הגשה](your_solution/outputs/)

## התקנה והרצה משורש המאגר

נבדק ב־Windows עם Python 3.9.6. התקינו Ollama והפעילו את השירות המקומי. צרו סביבה באמצעות `python -m venv .venv`. ב־PowerShell הפעילו `.\.venv\Scripts\Activate.ps1`, וב־Linux הפעילו `source .venv/bin/activate`.

```bash
python -m pip install -r your_solution/yourProjectCode/requirements.txt
ollama pull qwen2.5:7b
python your_solution/yourProjectCode/run_travel_agent.py --all --model qwen2.5:7b --verbose
python your_solution/yourProjectCode/run_travel_agent.py --scenario s2 --model qwen2.5:7b --output-dir local-results
```

הפרמטרים `--server` ו־`--timeout` קובעים את כתובת Ollama ואת זמן ההמתנה בשניות לקריאה. ברירת המחדל היא `http://127.0.0.1:11434` ו־900 שניות. להגדרה קבועה העתיקו את [קובץ הדוגמה](your_solution/yourProjectCode/.env.example) אל `.env` באותה תיקייה. הגדירו `LLM_PROVIDER=ollama` ו־`LLM_MODEL=qwen2.5:7b`. ללא בחירת מודל נשמרת ברירת המחדל של שלב 1, `qwen2.5:14b`. משתני הסביבה גוברים על הקובץ. אין להכניס מפתח למאגר.

הרצה מוצלחת מחליפה את צמד קובצי התרחיש בתיקיית הפלט. שגיאה או חיפוש ללא הכרעה מחזירים קוד 1 ומשאירים תוצרים קודמים במקומם. שמרו ניסויים בתיקייה נפרדת. בקשות, תשובות גולמיות, גרסאות ומדדים נשמרים מקומית תחת `your_solution/stage4-travel-agent/diagnostics/`.

## מומחים, בדיקות ואימות

```bash
python your_solution/yourProjectCode/specialists.py budget
python your_solution/yourProjectCode/specialists.py documents
python your_solution/yourProjectCode/specialists.py accessibility
python your_solution/yourProjectCode/specialists.py itinerary
python -m unittest discover -s your_solution/yourProjectCode -v
python instructions_and_data/selfValidationTool/validate.py
```

דוגמאות המומחים מכילות פסילות מכוונות ומחזירות קוד 2 בעת וטו. אפשר להוסיף `--tools-only` לבדיקה מקומית. בדיקות היחידה אינן דורשות Ollama. אם פלט הבודק ב־Windows נתקל בשגיאת קידוד, הגדירו ב־PowerShell את `$env:PYTHONIOENCODING="utf-8"` לפני ההרצה.

## זכויות יוצרים

כל החומרים בריפו זה הם קניינה של **Place IL**. אסור להעתיק אותם או להשתמש בהם מחוץ לאתגר ללא אישור מראש ובכתב מ־Place IL.

© Place IL
