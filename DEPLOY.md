BillMind deploy — baby steps
Two pieces: backend API on Render (free) and frontend on Vercel
(free, account already exists). Secrets are typed into dashboards by hand —
never into chat, never into GitHub.
0. Push the deploy files first
In the repo on your PC:
git add -A
git commit -m "Deploy prep: PORT-aware Docker CMD, env CORS, VITE_API_BASE, render.yaml"
git push
1. Backend on Render
render.com par account banao (GitHub se sign in karna sab se asaan hai).
Dashboard me New → Blueprint dabao, waki44/billmind repo select karo.
   Render render.yaml khud parh lega (API service + Postgres database).
Apply dabao. Render tum se ye values mangega (apne PC ki .env file
   se dekh kar likho):
GEMINI_API_KEY — PC wali .env se
QBO_CLIENT_ID, QBO_CLIENT_SECRET — PC wali .env se
QBO_REDIRECT_URI — abhi khaali chhor do, baad me set hoga
FRONTEND_ORIGINS — abhi khaali chhor do, step 2 ke baad set hoga
Deploy hone do (pehli dafa 5–10 minute lag sakte hain). Service ka URL
   note kar lo, jaise https://billmind-api.onrender.com.
Browser me <URL>/health kholo — {"status":"ok"} aana chahiye.
   (Free plan par service so jati hai; pehli request par 30–60 second lag
   sakte hain — ye normal hai.)
2. Frontend on Vercel
vercel.com → Add New → Project → waki44/billmind repo import karo.
Root Directory ko frontend set karo.
Environment Variables me add karo:
VITE_API_BASE = step 1 wala Render URL (jaise
     https://billmind-api.onrender.com, aakhir me / nahi)
Deploy dabao. Frontend ka URL note kar lo, jaise
   https://billmind.vercel.app.
3. Connect them
Render dashboard → billmind-api → Environment → FRONTEND_ORIGINS
   me Vercel wala URL likho → save (service khud restart ho jayegi).
Vercel wala URL kholo — upar "API connected" aana chahiye.
Ek invoice upload karke Process dabao — pipeline chalni chahiye.
4. QuickBooks (optional, demo ke baad)
Intuit app me nayi redirect URI add karo:
https://billmind-api.onrender.com/qbo/callback, phir Render par
QBO_REDIRECT_URI wahi set karke dobara connect karo. Sandbox bills phir
deployed app se bhi post honge.
Notes
Gmail sync deployed version me abhi nahi chalega (OAuth consent
  localhost par hua tha). Upload wala flow poora chalega. Gmail ko deployed
  redirect ke saath dobara consent karna alag step hai.
Render free Postgres 30 din baad expire hota hai — demo ke liye theek
  hai, permanent ke liye paid plan ya doosra host lagega.
Uploads Render ke disk par hain — free plan par restart ke baad purani
  uploaded files ja sakti hain (database rows rehte hain). Demo ke liye
  theek hai.