import asyncio, sys, tempfile, pathlib, logging, random, time, datetime as dt
sys.path.insert(0,'.')
logging.disable(logging.CRITICAL)
from aiogram import Bot, types as T
from aiogram.client.session.base import BaseSession
from aiogram.client.default import DefaultBotProperties
import bot as app
from database.db import Database
from services import cooldown, social, items, pets, duel as D
import handlers.games as games

CHAT=-1001; ADMIN=11111; A=22222; B=33333; CH=-1009
calls=[]
def user(i,bot=False): return T.User(id=i,is_bot=bot,first_name=f"u{i}",username=f"user{i}")
def member(i):
    if i==ADMIN:
        f={k:True for k,v in T.ChatMemberAdministrator.model_fields.items() if v.is_required() and k not in('user','status')}
        f['is_anonymous']=False
        return T.ChatMemberAdministrator(user=user(i),**f)
    return T.ChatMemberMember(user=user(i))
class S(BaseSession):
    async def close(self): pass
    async def stream_content(self,*a,**k): yield b''
    async def make_request(self,bot,m,timeout=None):
        n=type(m).__name__; calls.append((n,m))
        if n=='GetMe': return user(999,True)
        if n=='GetChatMember': return member(m.user_id)
        if n=='GetChatAdministrators': return [member(ADMIN)]
        if n.startswith('Send') or n=='EditMessageText':
            return T.Message(message_id=500,date=dt.datetime.now(),chat=T.Chat(id=CHAT,type='supergroup'))
        return True
mid=[0]
def msg(text,frm=A,reply=None,**kw):
    mid[0]+=1
    return T.Message(message_id=mid[0],date=dt.datetime.now(),chat=T.Chat(id=CHAT,type='supergroup',title='t'),
        from_user=user(frm,bot=frm==136817688),text=text,reply_to_message=reply,**kw)
def chmsg(text,**kw):
    return msg(text,136817688,sender_chat=T.Chat(id=CH,type='channel',title='Мой канал',username='mych'),**kw)
ok=0; bad=0
def check(name,cond,extra=''):
    global ok,bad
    if cond: ok+=1
    else: bad+=1; print('FAIL',name,str(extra)[:300])

async def main():
    db=Database(pathlib.Path(tempfile.mkdtemp())/'t.db'); await db.connect(); await db.init_schema()
    try: await body(db)
    finally: await db.close()
async def body(db):
    b=Bot('999:AAA',session=S(),default=DefaultBotProperties(parse_mode='HTML'))
    dp=app.build_dispatcher(db); u=[0]
    async def send(m):
        cooldown.reset(); calls.clear(); u[0]+=1
        await dp.feed_update(b,T.Update(update_id=u[0],message=m))
        return [c[0] for c in calls], ' | '.join(getattr(c[1],'text','') or '' for c in calls if c[0].startswith(('Send','Edit')))
    async def press(who,data):
        cooldown.reset(); calls.clear(); u[0]+=1
        await dp.feed_update(b,T.Update(update_id=u[0],callback_query=T.CallbackQuery(id='1',from_user=user(who),chat_instance='x',data=data,message=msg('m',999))))
        return ' | '.join(getattr(c[1],'text','') or '' for c in calls)
    def last_keys(): 
        m=[c[1] for c in calls if c[0]=='SendMessage' and c[1].reply_markup][-1]
        return [x.callback_data for x in m.reply_markup.inline_keyboard[0]]
    for x in (A,B): await send(msg('привет',x))
    b_msg=msg("y",B)
    # ---- engine unit tests
    rng=random.Random(1)
    fa,fb=D.Fighter(1,{D.ARMOR,D.SIGHT}),D.Fighter(2,{D.ARMOR})
    check('hit chance armor',abs(D.hit_chance(fa,fb)-0.25)<1e-9 and abs(D.hit_chance(fb,fa)-0.10)<1e-9)
    n=20000; hits=0
    for i in range(n):
        d=D.Duel(D.Fighter(1),D.Fighter(2),1); hits+= ('hit' == D.shoot(d,rng)[-1][0])
    check('base 40%',abs(hits/n-0.4)<0.02,hits/n)
    d=D.Duel(D.Fighter(1),D.Fighter(2,{D.MEDKIT}),1); rigged=type('R',(),{'random':lambda s:0.0})()
    ev=D.shoot(d,rigged); check('medkit saves once',not d.finished and ev[0][0]=='medkit' and d.turn==2)
    d.turn=1; ev=D.shoot(d,rigged); check('second lethal hit kills',d.finished and d.winner==1)
    d=D.Duel(D.Fighter(1),D.Fighter(2,{D.UNO}),1)
    check('uno swaps turn',D.play_uno(d,2) and d.turn==2 and not D.play_uno(d,2))
    check('uno not on own turn',not D.play_uno(D.Duel(D.Fighter(1,{D.UNO}),D.Fighter(2),1),1))
    seq=iter([0.9,0.1,0.9]); sr=type('R',(),{'random':lambda s:next(seq)})()
    d=D.Duel(D.Fighter(1,{D.SECOND}),D.Fighter(2),1); ev=D.shoot(d,sr)
    check('second chance retries and then misses',[e[0] for e in ev]==['miss','again','miss'] and d.turn==2,ev)
    d=D.Duel(D.Fighter(1,{D.SIGHT}),D.Fighter(2),1); d.finished=True
    check('sight consumed after duel','sight' in D.used_boosts(d,1))
    # ---- shop / items
    await social.add_coins(db,CHAT,A,5000)
    r=await send(msg('.магазин')); check('shop',('Броня' in r[1]) and ('Золотая ямочка' in r[1]),r)
    r=await send(msg('.купить броня 2')); check('buy boost',(await items.boosts_of(db,CHAT,A))=={'armor':2},r)
    r=await send(msg('.купить 12')); check('buy item',await social.balance(db,CHAT,A)==5000-240-1500,r)
    r=await send(msg('.купить 12')); check('item unique','уже есть' in r[1],r)
    r=await send(msg('.продать 12')); check('too early to sell','рано' in r[1],r)
    await db.execute("UPDATE user_items SET bought_at = bought_at - 4*86400")
    await db.execute("UPDATE item_market SET price = 310, prev = 320 WHERE item_id='hammer'")
    bal=await social.balance(db,CHAT,A); r=await send(msg('.продать 12'))
    check('sell after 3 days',await social.balance(db,CHAT,A)==bal+310 and 'Продано' in r[1],r)
    await db.execute("UPDATE item_market SET price = 250 WHERE item_id='crown'") # below floor in db
    await send(msg('.купить 11')); await db.execute("UPDATE user_items SET bought_at = bought_at - 4*86400")
    await db.execute("UPDATE item_market SET price = 301 WHERE item_id='crown'")
    # price walk bounds over a simulated 2 years
    for it in items.COLLECTIBLES:
        p,lo,hi=it.base,10**9,0
        for day in range(1,730):
            p=items._step(it,day,p); lo=min(lo,p); hi=max(hi,p)
        check(f'price bounds {it.code}',lo>=300 and hi<=it.base*3,(lo,hi))
    pr,_=await items.price_of(db,items.ITEM_BY_CODE['yamka'],now=time.time()+30*86400)
    check('price moves',300<=pr<=1500)
    r=await send(msg('.купить 3')); 
    # ---- pets
    await social.add_coins(db,CHAT,B,5000)
    r=await send(msg('.зоомагазин')); check('zoo','Ямокот' in r[1],r)
    r=await send(msg('.питомец купить кот Барсик')); check('buy pet','новый друг' in r[1],r)
    pid=(await pets.mine(db,CHAT,A))[0]['id']
    r=await send(msg(f'.питомец тренировать {pid}')); check('train','потренировался' in r[1],r)
    r=await send(msg(f'.питомец тренировать {pid}')); check('train cooldown','Отдых' in r[1] or 'Устал' in r[1],r)
    await send(msg('.питомец купить волк',B));
    r=await send(msg(f'.питомец выставить {pid} 700')); check('list pet','выставлен' in r[1],r)
    bal=await social.balance(db,CHAT,A); bb=await social.balance(db,CHAT,B)
    r=await send(msg(f'.питомец взять {pid}',B)); 
    check('market buy + fee',(await pets.get(db,CHAT,pid))['owner_id']==B and await social.balance(db,CHAT,A)==bal+665 and await social.balance(db,CHAT,B)==bb-700,r)
    r=await send(msg(f'.питомец продать {pid}',A)); check('cant sell foreign pet','нет' in r[1],r)
    r=await send(msg(f'.питомец продать {pid}',B)); check('sell to bot',(await pets.get(db,CHAT,pid)) is None,r)
    await send(msg('.питомец купить кот',A)); 
    r=await send(msg('.битва 100',A,reply=b_msg)); check('pet challenge','битву' in r[1],r)
    yes=last_keys()[0]
    r=await press(A,yes); check('only target accepts battle','Вызывали' in r or r=='',r)
    r=await press(B,yes); check('battle result','Победил' in r,r)
    r=await send(msg('.битва 100',A,reply=b_msg)); check('pets rest','отдыхает' in r[1],r)
    # ---- duel
    await social.add_coins(db,CHAT,A,1000); await social.add_coins(db,CHAT,B,1000)
    await items.buy_boost(db,CHAT,A,items.BOOST_BY_CODE['medkit'],1)
    r=await send(msg('.дуэль 100',A,reply=b_msg)); check('duel challenge','дуэль' in r[1],r)
    yes=last_keys()[0]
    r=await press(B,yes); check('duel started','Стреляет' in r,r)
    key=yes.split(':')[2]; m=games._matches[key]
    for _ in range(40):
        if m.duel.finished: break
        r=await press(m.duel.turn,f'dl:shoot:{key}')
    check('duel finished',m.duel.finished and key not in games._matches and not games._busy,r)
    check('duel payout',m.duel.winner is not None and 'забирает' in r or m.duel.winner is None,r)
    r=await send(msg('.дуэль 100',A,reply=chmsg('пост'))); check('channel cannot duel','кнопки' in r[1],r)
    # ---- channels
    r=await send(chmsg('.профиль')); check('channel profile',"Мой канал" in r[1],r)
    r=await send(chmsg('.ферма')); check('channel farm','Собрано' in r[1],r)
    check('channel wallet',await social.balance(db,CHAT,CH)>0)
    r=await send(msg('.профиль',A,reply=chmsg('пост'))); check('profile of channel','Мой канал' in r[1],r)
    r=await send(chmsg('.отношения',reply=b_msg)); check('channel proposes','предлагает' in r[1],r)
    r=await send(msg('.отношения',A,reply=chmsg('пост'))); check('cannot propose to channel','Канал' in r[1],r)
    anon=msg('текст',1087968824,sender_chat=T.Chat(id=CHAT,type='supergroup'))
    r=await send(msg('.ферма',1087968824,sender_chat=T.Chat(id=CHAT,type='supergroup'))); check('anon admin gets honest text','анонимном' in r[1],r)
    r=await send(msg('.профиль',A,reply=anon)); check('target anon admin refused',bool(r[1]),r)
    # ---- relationships
    r=await send(msg('.брак',A,reply=b_msg)); check('marry needs relationship','Сначала' in r[1],r)
    r=await send(msg('.отношения',A,reply=b_msg)); k=last_keys()[0]; await press(B,k)
    c=await social.couple_of(db,CHAT,A); check('relationship',c is not None and not c['married'])
    r=await send(msg('.свидание',A)); check('date','Любовь' in r[1],r)
    r=await send(msg('.свидание',B)); check('date cooldown','Следующее' in r[1],r)
    await social.add_coins(db,CHAT,A,500)
    r=await send(msg('.подарок 300',A)); check('gift partner love','Любовь' in r[1],r)
    r=await send(msg('.помолвка',A,reply=b_msg)); await press(B,last_keys()[0])
    check('engaged',(await social.couple_of(db,CHAT,A))['engaged']==1)
    r=await send(msg('.брак',A,reply=b_msg)); await press(B,last_keys()[0])
    c=await social.couple_of(db,CHAT,A); check('married',c['married']==1 and c['engaged']==0)
    r=await send(msg('.семья внести 200',A)); check('bank deposit',(await social.couple_of(db,CHAT,A))['bank']==200,r)
    r=await send(msg('.семья снять 500',B)); check('bank overdraw refused','Не вышло' in r[1],r)
    r=await send(msg('.семья',B)); check('family card','Семейный счёт' in r[1],r)
    await send(msg('.обнять',A,reply=b_msg)); check('rp love',(await social.couple_of(db,CHAT,A))['love']>=1)
    bal=await social.balance(db,CHAT,B)
    r=await send(msg('.развод да',A)); check('divorce splits bank',await social.balance(db,CHAT,B)==bal+100 and await social.couple_of(db,CHAT,A) is None,r)
    await send(msg('.дружба',A,reply=b_msg)); await press(B,last_keys()[0])
    r=await send(msg('.друзья',A)); check('friends','u33333' in r[1] or 'user' in r[1] or '33333' in r[1],r)
    # decline pause
    await send(msg('.отношения',A,reply=b_msg)); await press(B,last_keys()[1])
    r=await send(msg('.отношения',A,reply=b_msg)); check('decline pause','Недавно' in r[1],r)
    # ---- admin tag
    r=await send(msg('.тег Котик',ADMIN)); check('set tag','Котик' in r[1],r)
    r=await send(msg('.тег @evil https://t.me/x',ADMIN)); check('tag sanitized','@' not in r[1].split('<b>')[-1] and 'http' not in r[1],r)
    await send(msg('.тег Котик',ADMIN))
    r=await send(msg('.обнять',ADMIN,reply=b_msg)); check('rp uses own tag','Котик' in r[1],r)
    r=await send(msg('.тег чата Мур',ADMIN)); 
    anon_rp=msg('.обнять',1087968824,reply=b_msg,sender_chat=T.Chat(id=CHAT,type='supergroup'))
    r=await send(anon_rp); check('anon admin uses chat tag','Мур' in r[1],r)
    r=await send(msg('.тег Хак',A)); check('non-admin cannot set tag',not r[1],r)
    r=await send(msg('.профиль',B,reply=msg('z',ADMIN))); check('profile shows tag not name','Котик' in r[1] and 'u11111' not in r[1],r)
    check('custom rp names reserved',all(n in __import__('handlers.rp_custom',fromlist=['x']).reserved_names() for n in ('магазин','питомец','битва','тег')))

    # ---- duel settlement with all boosts, timeout autoplay, poll, simple games
    await social.add_coins(db,CHAT,A,1000); await social.add_coins(db,CHAT,B,1000)
    for who in (A,B):
        for code in ('armor','sight','medkit','uno','second'):
            await items.buy_boost(db,CHAT,who,items.BOOST_BY_CODE[code],1)
    before={A:await social.balance(db,CHAT,A),B:await social.balance(db,CHAT,B)}
    await send(msg('.дуэль 100',A,reply=b_msg)); yes=last_keys()[0]; await press(B,yes)
    key=yes.split(':')[2]; m=games._matches[key]
    check('stranger cannot press',"не участвуешь" in await press(777,f'dl:shoot:{key}'))
    for _ in range(60):
        if m.duel.finished: break
        await press(m.duel.turn,f'dl:shoot:{key}')
    w=m.duel.winner
    if w is None: check('draw keeps balances',await social.balance(db,CHAT,A)==before[A])
    else:
        l=B if w==A else A
        check('loser pays 100',await social.balance(db,CHAT,w)==before[w]+100 and await social.balance(db,CHAT,l)==before[l]-100,(w,))
    left=await items.boosts_of(db,CHAT,A)
    check('sight consumed after duel','sight' not in left,left)
    games.TURN_SECONDS=0.05
    await send(msg('.дуэль 10',A,reply=b_msg)); yes=last_keys()[0]; await press(B,yes); key=yes.split(':')[2]; m=games._matches[key]
    await asyncio.sleep(3)
    check('auto-fire finishes idle duel',m.duel.finished and not games._busy,(m.duel.shots,))
    r=await send(msg('.опрос Пицца? | да | нет',A)); check('poll','SendPoll' in r[0],r)
    for c in ('.монетка 5 орёл','.кубик 5','.слоты 5','.топ','.игры','.профиль','.рюкзак','.коллекция','.питомцы','.рынок'):
        r=await send(msg(c,A)); check(c,bool(r[1]) or 'SendDice' in r[0],r)
    print(f'passed {ok}, failed {bad}')
async def runner():
    t=asyncio.ensure_future(main())
    done,_=await asyncio.wait({t},timeout=60)
    if not done:
        print('HANG: stacks of pending tasks')
        for task in asyncio.all_tasks():
            if task is not asyncio.current_task(): task.print_stack(limit=6)
        t.cancel()
    else:
        t.result()
asyncio.run(runner())
