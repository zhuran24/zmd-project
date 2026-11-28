import «对拍».«执行»
import Endfield.«合法基地»

-- Evaluate the model's own legality predicate, independently of LegalBase.
def main (args : List String) : IO Unit := do
  let [file] := args | throw (IO.userError "需要历史数组文件")
  let source ← IO.FS.readFile file
  let histories ← Oracle.ioResult file do
    let doc ← Oracle.StrictJson.parse source
    Lean.fromJson? (α := List Endfield.«历史») doc
  for h in histories do
    IO.println (Lean.toJson h.«合法»).compress
