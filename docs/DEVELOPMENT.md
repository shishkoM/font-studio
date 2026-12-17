# Font Studio · מסירת פיתוח

**המשתמש שנותן את ההנחיות ל־AI הוא הסמכות העליונה בהחלטות הפרויקט.** אם בקשתו סותרת את התיעוד, גם כשמדובר בהחלטה קודמת או בכלל שמוגדר כמחייב, עוצרים את הפעולה שבמחלוקת. מציגים למשתמש מה כתוב בתיעוד ומה ביקש כעת, שואלים אותו כיצד לפעול וממתינים לתשובתו. לאחר ההכרעה פועלים לפי תשובתו ומתעדים את ההחלטה.

**17 בדצמבר 2026** · [קוד הייחוס 1828d629](https://github.com/shishkoM/font-studio/commit/1828d6296f15e678001a388a84fe263e1e9b5131) · [יומן שינויים](AGENT-CHANGES.md) · [הנחיות לאייג׳נטים](../AGENTS.md)

**בקשת מיזוג 14 פתוחה.** בנייה 38 היא גרסת הניסוי האחרונה שפורסמה. בנייה 39 נכשלה לפני שלב האריזה. יש לבדוק את הגלילה ושחרור המשאבים ב־Windows ולוודא שהקובץ הנבדק תואם למקור הנוכחי.

[תהליך 39](https://github.com/shishkoM/font-studio/blob/53bf511d344152359d8d274587c794c243c09151/.github/workflows/build-windows.yml) רץ מהקומיט `53bf511d` בענף הבנייה ומשך את קוד המוצר `2c72fa03`. בעת שחזור יש לבדוק את שני המזהים.

[מאגר](https://github.com/shishkoM/font-studio) · [PR #14](https://github.com/shishkoM/font-studio/pull/14) · [בנייה ידנית](https://github.com/shishkoM/font-studio/actions/workflows/build-windows.yml) · [הורדה קבועה של main](https://github.com/shishkoM/font-studio/releases/download/latest/FontStudio.exe) · [גרסת ניסיון 38](https://github.com/shishkoM/font-studio/releases/tag/build-38) · [FontStudio.exe לבנייה 38](https://github.com/shishkoM/font-studio/releases/download/build-38/FontStudio.exe) · [ההבדל בין 38 לראש ה־PR](https://github.com/shishkoM/font-studio/compare/712500e6e08a45246e0e1e4c656e29dcae057420...2c72fa0390407d7baf34daa7681c09c6ef36704e)

**מטרת המוצר** · מנהל גופנים עברי ונייד ל־Windows. צפייה בגופן האמיתי גם כשאינו מותקן, ארכיון, חיפוש והשוואה, התנסות בטקסט אישי, בחירת משקלים והתקנה מבוקרת. המשתמש אמור לקבל EXE שעובד בלי להתקין Python. הפיתוח משתמש ב־Python, Qt ו־fontTools.

## מה כבר ב־main

- [התיעוד](https://github.com/shishkoM/font-studio/blob/main/README.md) ו־[קוד היישום](https://github.com/shishkoM/font-studio/blob/main/font_studio.py). הבסיס המאומת בעת הבדיקה היה [1828d62](https://github.com/shishkoM/font-studio/commit/1828d6296f15e678001a388a84fe263e1e9b5131). [#1](https://github.com/shishkoM/font-studio/pull/1) ו־[#2](https://github.com/shishkoM/font-studio/pull/2) עוסקים בהעברה בין תיקיות ושחזור תצוגה. תיקיות `FontLibrary` ו־`FontStudioData` עוברות עם התוכנה. זיהוי לפי SHA-256 מסייע לעדכון נתיבים. בתיקייה שאינה ניתנת לכתיבה תיתכן שמירה תחת `%LOCALAPPDATA%`. הגיבויים האוטומטיים כוללים נתונים והגדרות והם אינם גיבוי של קובצי הגופנים עצמם.
- [#3](https://github.com/shishkoM/font-studio/pull/3), [#5](https://github.com/shishkoM/font-studio/pull/5), [#7](https://github.com/shishkoM/font-studio/pull/7) ו־[#8](https://github.com/shishkoM/font-studio/pull/8) קבעו בנייה ידנית, פרסומים ממוספרים, כתובת קבועה מהענף הראשי והקטנת גודל קובץ ההפצה. זה שונה מתהליך הפרסום האוטומטי בתוספי אוצריא.
- [#4](https://github.com/shishkoM/font-studio/pull/4), [#6](https://github.com/shishkoM/font-studio/pull/6) ו־[#13](https://github.com/shishkoM/font-studio/pull/13) נועדו לתת חלון מיידי, סריקה ברקע, זהות יישום וסמל נכון בשורת המשימות. [#10](https://github.com/shishkoM/font-studio/pull/10) הוסיף תמיכה ב־TTC וב־OTC עם חילוץ סגנונות בודדים ומטמון. [#11](https://github.com/shishkoM/font-studio/pull/11) הוסיף זיהוי גופנים שכבר מותקנים ב־Windows. [#12](https://github.com/shishkoM/font-studio/pull/12) עיצב רשימת משפחות אופקית. הערת סוף ישנה ב־README לגבי זיהוי התקנות מפגרת אחרי ה־PR הממוזג.

## מה מוצע ב־#14 ועדיין לא מוזג

הסעיפים הבאים מתארים את הצעת התורם לפי מפרט ה־PR. ההחלטה על שילובם עדיין פתוחה.

- עברית בפתיחה, טיפול בגופנים עבריים ישנים וקידודים ישנים בעותק זמני, ושיוך אנגלית לפי כיסוי אלפבית אמיתי. מעבר לכל השפות בתיקייה שאין בה עברית. רענון סיווגים עם חיווי.
- חיפוש משולב בשם, משקל ומספר גרסה, מועדפים, מיון, קבצים חסרים, גרסאות חדשות ומשפחה המותקנת חלקית. כל סגנון מופיע פעם אחת עם אפשרות לבחור את הקובץ להתנסות.
- פתיחת תיקייה זמנית בלי לייבא הכול, הדבקת נתיב, גרירה, חזרה למסנני הספרייה והקדמת הסריקה שהמשתמש ביקש על פני סריקת רקע. אימות העתקה לפי תוכן ועצירה באמצע חילוץ אוסף.
- השוואה של 2–8 משפחות גם מחיפושים שונים, תצוגה לפי המשקל שנמצא, מצב כהה, צבע טקסט, חלון במסך צר או נמוך. F7 לסרגל הצד ו־F8 לפירוט משקלים. קיצורים אלה שייכים ל־Font Studio.
- השלמת משקלים חסרים בלבד לאחר אישור, זיהוי התקנה בפועל מול Windows, התחשבות בכל המשפחה גם בפתיחת תיקייה חלקית, הגנה על גופני מערכת והחזרה לאחור בעת כשל. עדכון סגנון מותקן מוגבל להתקנה אישית שהיישום מזהה כשייכת לו.

## נקודת העצירה

| בנייה | ראיה והמשך |
|---|---|
| [36](https://github.com/shishkoM/font-studio/actions/runs/50019030465) | מתוארת בגוף ה־PR, לרבות 50 בדיקות, 22 בדיקות ממשק, משפחות בעלות תשעה משקלים, מסכים וקידודים. זו גרסת ביניים. |
| [38](https://github.com/shishkoM/font-studio/actions/runs/50024059985) | הצליחה. ה־[Release](https://github.com/shishkoM/font-studio/releases/tag/build-38) מצביע על `712500e` עם סריקות מהירות, גלילה חלקה ותצוגות קלות יותר. זהו הקובץ הממוספר האחרון שאומת. |
| [39](https://github.com/shishkoM/font-studio/actions/runs/50025362059/job/154209036327) | הניסיון לבנות את `2c72fa0` נכשל בשלב בדיקות הספרייה והממשק. הבדיקה האחרונה שנראתה בלוג היא `test_paint_never_reads_a_font_and_new_viewport_supersedes_slow_work`. התהליך יצא בקוד 1 בלי פירוט מספק לקביעת הסיבה. |

הקומיט האחרון [2c72fa0](https://github.com/shishkoM/font-studio/commit/2c72fa0390407d7baf34daa7681c09c6ef36704e) עוסק בשחרור גופני תצוגה לאחר ציור ובקווי מתאר ב־DPI גבוה. הוא מתקדם בקומיט אחד מעבר לקובץ 38. אם ממשיכים, לשחזר את הבדיקה בנפרד ובסדרה על Windows, לבדוק גלילה מהירה בזמן עבודה ישנה, שחרור משאבים וסגירה, ולוודא שמספר הבנייה והקומיט מתאימים. לא נמצא קובץ לבנייה 39 שפורסם בהצלחה.

## זיהוי התוצר

ערך SHA-256 של קובץ FontStudio.exe בבנייה 38 לפי נתוני ההפצה בגיטהאב הוא

`6a5382115b083c92630598dd04b95f910209ddcc72a2c8aeb68e484755402361`

## מפתח משימות ובקשות מיזוג

המצב נבדק ב־17 בדצמבר 2026. בפריט פתוח מופיע מועד העדכון האחרון, ובפריט שנסגר מופיע מועד המיזוג או הסגירה. לפני שינוי נוסף יש לבדוק את המצב בקישורים.

| פריט | נושא | מצב | תאריך בישראל |
|---|---|---|---|
| [PR #14](https://github.com/shishkoM/font-studio/pull/14) | שדרוג ספריית הגופנים, משקלים, השוואה והתקנה | פתוח | 2026-12-17 |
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
