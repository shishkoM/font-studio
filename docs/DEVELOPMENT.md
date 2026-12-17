# Font Studio · מסירת פיתוח

**המשתמש שנותן את ההנחיות ל־AI הוא הסמכות העליונה בהחלטות הפרויקט.** אם בקשתו סותרת את התיעוד, גם כשמדובר בהחלטה קודמת או בכלל שמוגדר כמחייב, עוצרים את הפעולה שבמחלוקת. מציגים למשתמש מה כתוב בתיעוד ומה ביקש כעת, שואלים אותו כיצד לפעול וממתינים לתשובתו. לאחר ההכרעה פועלים לפי תשובתו ומתעדים את ההחלטה.

**17 בדצמבר 2026** · [בקשת מיזוג 14](https://github.com/shishkoM/font-studio/pull/14) · [יומן שינויים](AGENT-CHANGES.md) · [הנחיות לאייג׳נטים](../AGENTS.md)

השיפורים שנבדקו בבנייה 49 [מוזגו ל־`main`](https://github.com/shishkoM/font-studio/commit/fde7d388f306482c1a8e10ca49dc013ed5e70e7a). לאחר [מחיקת 14 ענפים](https://github.com/shishkoM/font-studio/actions/runs/50056559894) נשאר רק `main`. ריצה 51 הייתה פעולת תחזוקה. הגרסה להורדה נשארה 49. [קוד המוצר שנארז](https://github.com/shishkoM/font-studio/commit/10a4ce5f582d99907ff31e302bbd743db4bd6ca5) כולל את שיפורי הסריקה והגלילה ואת האריזה המצומצמת. [הורדה קבועה](https://github.com/shishkoM/font-studio/releases/download/latest/FontStudio.exe) · [הורדה של בנייה 49](https://github.com/shishkoM/font-studio/releases/download/build-49/FontStudio.exe) · [בנייה ידנית](https://github.com/shishkoM/font-studio/actions/workflows/build-windows.yml)

**מטרת המוצר** · מנהל גופנים עברי ונייד ל־Windows. צפייה בגופן האמיתי גם כשאינו מותקן, ארכיון, חיפוש והשוואה, התנסות בטקסט אישי, בחירת משקלים והתקנה מבוקרת. המשתמש אמור לקבל EXE שעובד בלי להתקין Python. הפיתוח משתמש ב־Python, Qt ו־fontTools.

## רקע לפיתוח

- [התיעוד](https://github.com/shishkoM/font-studio/blob/main/README.md) ו־[קוד היישום](https://github.com/shishkoM/font-studio/blob/main/font_studio.py). לפני הוספת מסמכי הפיתוח הבסיס היה [1828d62](https://github.com/shishkoM/font-studio/commit/1828d6296f15e678001a388a84fe263e1e9b5131). [#1](https://github.com/shishkoM/font-studio/pull/1) ו־[#2](https://github.com/shishkoM/font-studio/pull/2) עוסקים בהעברה בין תיקיות ושחזור תצוגה. תיקיות `FontLibrary` ו־`FontStudioData` עוברות עם התוכנה. זיהוי לפי SHA-256 מסייע לעדכון נתיבים. בתיקייה שאינה ניתנת לכתיבה תיתכן שמירה תחת `%LOCALAPPDATA%`. הגיבויים האוטומטיים כוללים נתונים והגדרות והם אינם גיבוי של קובצי הגופנים עצמם.
- [#3](https://github.com/shishkoM/font-studio/pull/3), [#5](https://github.com/shishkoM/font-studio/pull/5), [#7](https://github.com/shishkoM/font-studio/pull/7) ו־[#8](https://github.com/shishkoM/font-studio/pull/8) קבעו בנייה ידנית, פרסומים ממוספרים, כתובת קבועה מהענף הראשי והקטנת גודל קובץ ההפצה. זה שונה מתהליך הפרסום האוטומטי בתוספי אוצריא.
- [#4](https://github.com/shishkoM/font-studio/pull/4), [#6](https://github.com/shishkoM/font-studio/pull/6) ו־[#13](https://github.com/shishkoM/font-studio/pull/13) נועדו לתת חלון מיידי, סריקה ברקע, זהות יישום וסמל נכון בשורת המשימות. [#10](https://github.com/shishkoM/font-studio/pull/10) הוסיף תמיכה ב־TTC וב־OTC עם חילוץ סגנונות בודדים ומטמון. [#11](https://github.com/shishkoM/font-studio/pull/11) הוסיף זיהוי גופנים שכבר מותקנים ב־Windows. [#12](https://github.com/shishkoM/font-studio/pull/12) עיצב רשימת משפחות אופקית.

## השיפורים ב־#14

- עברית בפתיחה, טיפול בגופנים עבריים ישנים וקידודים ישנים בעותק זמני, ושיוך אנגלית לפי כיסוי אלפבית אמיתי. מעבר לכל השפות בתיקייה שאין בה עברית. רענון סיווגים עם חיווי.
- חיפוש משולב בשם, משקל ומספר גרסה, מועדפים, מיון, קבצים חסרים, גרסאות חדשות ומשפחה המותקנת חלקית. כל סגנון מופיע פעם אחת עם אפשרות לבחור את הקובץ להתנסות.
- פתיחת תיקייה זמנית בלי לייבא הכול, הדבקת נתיב, גרירה, חזרה למסנני הספרייה והקדמת הסריקה שהמשתמש ביקש על פני סריקת רקע. אימות העתקה לפי תוכן ועצירה באמצע חילוץ אוסף.
- השוואה של 2–8 משפחות גם מחיפושים שונים, תצוגה לפי המשקל שנמצא, מצב כהה, צבע טקסט, חלון במסך צר או נמוך. F7 לסרגל הצד ו־F8 לפירוט משקלים. קיצורים אלה שייכים ל־Font Studio.
- השלמת משקלים חסרים בלבד לאחר אישור, זיהוי התקנה בפועל מול Windows, התחשבות בכל המשפחה גם בפתיחת תיקייה חלקית, הגנה על גופני מערכת והחזרה לאחור בעת כשל. עדכון סגנון מותקן מוגבל להתקנה אישית שהיישום מזהה כשייכת לו.

- סריקה חוזרת נעזרת בנתוני קבצים שכבר אומתו. בזמן גלילה התוכנה מציירת טקסט פשוט ברקע לפי צורות האותיות בקובץ. שלוש קבוצות XZ מכילות את ספריות הממשק ומאפשרות שימוש בקובץ נייד יחיד ללא הורדת רכיבים נוספת.

## גרסה ובדיקות

| ריצה | תוצאה |
|---|---|
| [39](https://github.com/shishkoM/font-studio/actions/runs/50025362059) | בדיקת ציור ברקע נכשלה ב־Windows. בניסויים הבאים זוהתה תקלה בשחרור הגופן. מנגנון התצוגה הוחלף ונבדק גם במעבר בין שתי גרסאות בעלות שם זהה. |
| [45](https://github.com/shishkoM/font-studio/actions/runs/50049317329) | בדיקות התצוגה, הסריקה והתקנת תשעה משקלים עברו. בשני סבבי גלילה הזיכרון התייצב סביב 109 MiB. |
| [49](https://github.com/shishkoM/font-studio/actions/runs/50052768770) | 60 בדיקות ועוד 26 בדיקות ממשק בחלונות Windows. ה־EXE נבדק גם בשדרוג מ־45 עם מועדפים, בייבוא TTF,‏ OTF ו־TTC ובהתקנה למשתמש הנוכחי. |
| [50](https://github.com/shishkoM/font-studio/actions/runs/50053612913) | הקישור הקבוע עודכן לקובץ של בנייה 49. שני קובצי ההורדה נמצאו זהים לקובץ שנבדק. |

גודל `FontStudio.exe` בבנייה 49 הוא 18,220,068 בתים (17.38 MiB). ערך SHA-256 של הקובץ הוא

`0feb60af4f3208c5219db0b79bab1414eb5b1a2c6b7831e27446e5eb5a77301a`

כדי לפרסם בנייה חדשה יש לבחור את `main` ב־Run workflow. מיזוג לבדו אינו מפעיל בנייה. ענף השיפורים נמחק. ההרשאה לעדכון הקישור הקבוע נשמרה לשם `improve/font-studio-library` למקרה שהענף ייווצר מחדש. בעת בדיקת גרסה יש להבדיל בין מספר הבנייה לבין ריצה נפרדת לאימות קישור ההורדה.

## מפתח משימות ובקשות מיזוג

המצב נבדק ב־17 בדצמבר 2026. בפריט פתוח מופיע מועד העדכון האחרון, ובפריט שנסגר מופיע מועד המיזוג או הסגירה. לפני שינוי נוסף יש לבדוק את המצב בקישורים.

| פריט | נושא | מצב | תאריך בישראל |
|---|---|---|---|
| [PR #14](https://github.com/shishkoM/font-studio/pull/14) | שדרוג ספריית הגופנים, משקלים, השוואה והתקנה | מוזג | 2026-12-17 |
| [PR #13](https://github.com/shishkoM/font-studio/pull/13) | אתחול וסמל שורת משימות | מוזג | 2026-11-05 |
| [PR #12](https://github.com/shishkoM/font-studio/pull/12) | תצוגת משפחות אופקית | מוזג | 2026-11-05 |
| [PR #11](https://github.com/shishkoM/font-studio/pull/11) | זיהוי גופנים מותקנים ב־Windows | מוזג | 2026-11-05 |
| [PR #10](https://github.com/shishkoM/font-studio/pull/10) | אוספי TTC ו־OTC | מוזג | 2026-11-05 |
| [PR #8](https://github.com/shishkoM/font-studio/pull/8) | צמצום גודל ה־EXE | מוזג | 2026-11-05 |
| [PR #7](https://github.com/shishkoM/font-studio/pull/7) | קישור קבוע להורדה | מוזג | 2026-11-05 |
| [PR #6](https://github.com/shishkoM/font-studio/pull/6) | חלון מיידי וזהות יישום | מוזג | 2026-11-03 |
| [PR #5](https://github.com/shishkoM/font-studio/pull/5) | פרסום בנייה ידנית בהפצות | מוזג | 2026-11-03 |
| [PR #4](https://github.com/shishkoM/font-studio/pull/4) | הצגה מיידית עם טעינה גלויה | מוזג | 2026-11-03 |
| [PR #3](https://github.com/shishkoM/font-studio/pull/3) | בנייה לפי דרישה | מוזג | 2026-11-03 |
| [PR #2](https://github.com/shishkoM/font-studio/pull/2) | תצוגה מקדימה אחרי העברת תיקיות | מוזג | 2026-11-03 |
| [PR #1](https://github.com/shishkoM/font-studio/pull/1) | ניידות הספרייה | מוזג | 2026-11-03 |
