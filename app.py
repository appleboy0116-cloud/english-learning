import os, sqlite3, random, json, secrets, hmac
from flask import Flask, request, session, jsonify, render_template_string, abort, Response
app=Flask(__name__)
app.secret_key=os.environ.get('SECRET_KEY') or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Lax',SESSION_COOKIE_SECURE=os.environ.get('HTTPS','1')=='1')
DB=os.environ.get('DB_PATH','learning.db')
words=[('week','星期','名'),('Monday','星期一','名'),('Tuesday','星期二','名'),('Wednesday','星期三','名'),('basketball','籃球','名'),('Thursday','星期四','名'),('Friday','星期五','名'),('Saturday','星期六','名'),('birthday','生日','名'),('party','派對','名'),('Sunday','星期日','名'),('day','日','名'),('weekend','週末','名'),('noon','中午','名'),('wake up','醒來','動片'),('look for','尋找','動片'),('Hurry up.','快一點。','句'),('by the way','順帶一提','副片'),('join','參加；加入','動'),('group','團體；隊伍','名'),('chat','談話','名／動'),('tonight','今晚','副'),('meeting','會議','名'),('p.m.','下午；晚上','副'),('life','生活','名'),('prepare','準備','動'),('o’clock','……點鐘','副'),('everyone','每個人；各位','代'),('a.m.','上午；凌晨','副'),('city','城市','名'),('say','說','動'),('sun','太陽','名'),('rise','上升','動'),('shine','照耀；發光','動'),('dinner','晚餐','名')]
def db():
 c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; c.execute('create table if not exists runs(id text primary key, seat integer, started text default current_timestamp, questions text, answers text default "{}", finished text)'); return c
@app.after_request
def headers(r):
 r.headers['X-Robots-Tag']='noindex, nofollow'; r.headers['Cache-Control']='no-store'; return r
@app.get('/')
def home(): return render_template_string(open('index.html').read())
@app.get('/robots.txt')
def robots(): return 'User-agent: *\nDisallow: /\n'
@app.post('/login')
def login():
 seat=request.json.get('seat');
 if type(seat)!=int or not 1<=seat<=12: abort(400)
 c=db(); old=c.execute('select questions from runs where seat=? order by rowid desc limit 1',(seat,)).fetchone(); prev=json.loads(old[0]) if old else {}; qs={}
 for k in ['listen','speak','read','write']:
  pool=[i for i in range(35) if i not in [q['i'] for q in prev.get(k,[])]]; ids=random.sample(pool,10); qs[k]=[]
  for i in ids:
   w,z,p=words[i]; opts=random.sample([x[1] for x in words if x[1]!=z],3)+[z]; random.shuffle(opts); qs[k].append({'i':i,'options':opts})
 rid=secrets.token_urlsafe(24); c.execute('insert into runs(id,seat,questions) values(?,?,?)',(rid,seat,json.dumps(qs))); c.commit(); session.clear(); session['run']=rid; return jsonify(qs)
@app.post('/answer')
def answer():
 c=db(); r=c.execute('select * from runs where id=?',(session.get('run'),)).fetchone();
 if not r: abort(401)
 d=request.json; k=d.get('kind'); n=d.get('n'); qs=json.loads(r['questions']); a=json.loads(r['answers']);
 if k not in qs or type(n)!=int or not 0<=n<10: abort(400)
 w,z,p=words[qs[k][n]['i']]; expected=z if k in ['listen','read'] else w; norm=lambda s: ''.join(ch for ch in s.lower() if ch.isalnum()); val=str(d.get('value',''))[:300]; correct=norm(val)==norm(expected) or (w=='everyone' and norm(val)=='everybody' and k in ['speak','write']); key=f'{k}-{n}'
 if key not in a: a[key]={'correct':correct,'value':val,'expected':expected}
 c.execute('update runs set answers=?, finished=case when ?=40 then current_timestamp else finished end where id=?',(json.dumps(a),len(a),r['id'])); c.commit(); return jsonify(a[key])
@app.route('/admin',methods=['GET','POST'])
def admin():
 if request.method=='POST':
  pw=os.environ.get('ADMIN_PASSWORD',''); supplied=request.form.get('password','');
  if pw and hmac.compare_digest(pw,supplied): session.clear(); session['admin']=True
  else: return '登入失敗',403
 if not session.get('admin'): return '<meta charset=utf-8><form method=post><h1>教師登入</h1><input type=password name=password required><button>登入</button></form>'
 rows=[]
 for r in db().execute('select * from runs order by rowid desc'):
  a=json.loads(r['answers']); scores=[sum(v['correct'] for key,v in a.items() if key.startswith(k))*2.5 for k in ['listen','speak','read','write']]; rows.append((r['seat'],r['started'],r['finished'],len(a),*scores, json.dumps([v for v in a.values() if not v['correct']],ensure_ascii=False)))
 return render_template_string('<meta charset=utf-8><h1>教師管理中心（UTC時間）</h1><a href="/">首頁</a> <a href="/logout">登出</a><table border=1><tr>{% for h in headers %}<th>{{h}}</th>{% endfor %}</tr>{% for row in rows %}<tr>{% for v in row %}<td>{{v}}</td>{% endfor %}</tr>{% endfor %}</table>',rows=rows,headers=['座號','開始','完成','進度/40','聽','說','讀','寫','錯題'])
@app.get('/logout')
def logout(): session.clear(); return '<a href="/">返回首頁</a>'
@app.get('/words')
def vocab(): return jsonify(words)
if __name__=='__main__': app.run(host='0.0.0.0',port=int(os.environ.get('PORT',8080)))
