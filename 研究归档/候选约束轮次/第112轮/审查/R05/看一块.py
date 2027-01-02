
import sys; sys.argv=["x"]; from 逐货单机 import *
A={d["号"]:d for d in pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl","rb"))}
for n in sys.stdin.read().split():
    d=A[n]; k=地(d); print(n,d["W"],d["H"],"压",round(d["压"],3),"箱",d["箱"],[(m,fits(k,m)) for m in d["规格"] if not fits(k,m)[1]])
