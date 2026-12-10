python lrc_to_csv.py

siglus-ssu -c --tmp cache ss_utf8 binary\1st_beat\Scene.pck.recompile
siglus-ssu -d --c dat\comments.csv binary\1st_beat\dat\comments.dbs
siglus-ssu -d --c dat\crowsong.csv binary\1st_beat\dat\crowsong.dbs
siglus-ssu -d --c dat\alchemy.csv binary\1st_beat\dat\alchemy.dbs
siglus-ssu -d --c dat\mysong.csv binary\1st_beat\dat\mysong.dbs
siglus-ssu -d --c dat\thousandenemies.csv binary\1st_beat\dat\thousandenemies.dbs
siglus-ssu -d --c dat\mysoul.csv binary\1st_beat\dat\mysoul.dbs

@echo off

cd binary\1st_beat\
del Gameexe.dat.recompile
ren "Gameexe.dat" "Gameexe.dat.recompile"
cd ..\
cd ..\

@echo on
python comment_check.py

icacls "binary" /setintegritylevel "(OI)(CI)Medium" /Q >nul 2>&1
icacls "binary\*" /setintegritylevel Medium /T /C /Q >nul 2>&1

pause