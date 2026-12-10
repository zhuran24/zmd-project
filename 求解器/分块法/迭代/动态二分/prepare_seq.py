"""核对归档表与定稿快照，冻结本批的历史正例集。"""
from shutil import copyfile
from subprocess import run
from common_u import HERE, RUN, read
from common_u import output
from gate import historical



def main():
    archive = RUN.with_name("分块迭代-双引擎合拢")
    for name in ("混装包络证明.json", "裸机身包络.json"):
        frozen = archive / "四档定稿" / name
        if read(archive / name) != read(frozen):
            raise ValueError(f"前沿表与冷核快照不同：{name}")
        copyfile(frozen, RUN / name)
    output(RUN / "门槛正例.json", list(historical().values()))
    run([HERE.parents[1] / "下层/编译"], check=True)
    build = RUN / "构建/下层"
    src = HERE.parents[1] / "下层/src/router.cpp"
    patched = build / "router-dynamic.cpp"
    # Keep the native search and its coverage predicate; donated poles are
    # outside the box and must never enter the occupancy grid.
    code = src.read_text()
    def replace_once(before, after):
        nonlocal code
        if code.count(before) != 1:
            raise ValueError("下层 router 接口已变")
        code = code.replace(before, after)
    replace_once("void evaluate(State&s){", """vector<Body> donated;
void evaluate(State&s){""")
    replace_once("bool ok=false;for(auto&p:s.body)", """bool ok=any_of(donated.begin(),donated.end(),
            [&](const Body& pole){return supplies(pole,s.body[i]);});for(auto&p:s.body)""")
    replace_once("int main(int argc,char**argv){", """int main(int argc,char**argv){
    if(const char* str=getenv("ZMD_DONORS")){
        istringstream input(str);
        int x,y;
        while(input>>x>>y) donated.push_back({2,x,y,2,2,0});
    }""")
    code = "#include <sstream>\n" + code
    binary = build / "bin/router-dynamic"
    if not binary.exists() or not patched.exists() or patched.read_text() != code:
        patched.write_text(code)
        run(["c++","-std=c++20","-O3","-DNDEBUG",patched,"-o",binary],check=True)



if __name__ == "__main__":
    main()
