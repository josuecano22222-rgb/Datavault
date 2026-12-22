import statistics, threading, time
import frappe
from datavault import benchmark, tmp_old_engine as old
from datavault.search import engine as new
def ms(f, n=3):
    f(); t=[]
    for _ in range(n):
        s=time.perf_counter(); f(); t.append((time.perf_counter()-s)*1000)
    return round(statistics.median(t))
def searches(r):
    out={}
    for label,q in (("example","example"),("rare",r)):
        out[label]=[ms(lambda:old.execute_search(q)),ms(lambda:new.execute_search(q)),ms(lambda:new.execute_search(q,exact_total=False))]
    return out
def run():
    frappe.db.auto_commit_on_many_writes=0
    out={}
    rid=frappe.generate_hash(length=6)
    benchmark._generate_synthetic(100000,rid); r=f"name-{rid}-49999"
    out["uncommitted"]=searches(r)
    frappe.db.commit()
    out["committed"]=searches(r)
    from datavault.datavault_config import VALUE_FIELDS
    for d in ("Datavault Entry",*(c[0] for c in VALUE_FIELDS.values())): frappe.db.sql_ddl(f"ANALYZE TABLE `tab{d}`")
    frappe.db.commit()
    out["analyzed"]=searches(r)
    T="`tabUsername Datavault`"
    for k,c in {"none":"username<>'x'","like":"username like %(v)s","general":"username collate utf8mb4_general_ci like %(v)s","bin":"username collate utf8mb4_bin like %(v)s","lowbin":"lower(username) collate utf8mb4_bin like %(v)s","instr":"instr(username,%(i)s)","lbin2":"cast(lower(username) as binary) like cast(%(v)s as binary)","rlike":"username rlike %(i)s"}.items():
        try: out[k]=ms(lambda: frappe.db.sql(f"select name from {T} where {c} limit 1001" if k!="none" else f"select count(*) from {T} where {c}",dict(v=f"%{r}%",i=r)))
        except Exception as e: out[k]=str(e)[:60]
    out["coll"]=frappe.db.sql("select collation_name from information_schema.columns where table_schema=database() and table_name='tabUsername Datavault' and column_name='username'")[0][0]
    out["plan"]=[list(map(str,x)) for x in frappe.db.sql(f"explain select name from {T} where username like '%zz%' limit 1001")]
    site=frappe.local.site
    for w in (8,):
        L=[];E=[];end=time.time()+15
        def work(k):
            frappe.init(site); frappe.connect(); i=k
            while time.time()<end:
                i+=97; s=time.time()
                try: new.execute_search("example" if i%10==0 else f"name-{rid}-{i%50000}",exact_total=False); L.append(time.time()-s)
                except Exception as e: E.append(type(e).__name__)
                frappe.db.rollback()
            frappe.destroy()
        th=[threading.Thread(target=work,args=(k,)) for k in range(w)]; [t.start() for t in th]; [t.join() for t in th]
        L.sort(); out[f"load{w}"]=[len(L)/15,L[len(L)//2],L[int(len(L)*.95)],len(E)]
    print("PROBE",out)
