if exists('b:current_syntax')
  finish
endif
syn match dbTreeBranch /^\s*[+~-]/
syn match dbTreeError /\[error:.*\]$/
syn match dbTreeEmpty /\[empty\]$/
syn match dbTreeEngine /(\(mysql\|postgresql\|sqlite\))$/
hi def link dbTreeBranch Special
hi def link dbTreeError ErrorMsg
hi def link dbTreeEmpty Comment
hi def link dbTreeEngine Type
let b:current_syntax = 'dbtree'
