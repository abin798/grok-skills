use framework "AppKit"
use scripting additions

on waitForWindow(wanted)
 tell application "System Events" to tell process "wpsoffice"
  repeat 100 times
   if exists window wanted then return true
   delay 0.1
  end repeat
 end tell
 error "Window did not appear: " & wanted
end waitForWindow

on waitForWindowClosed(wanted)
 tell application "System Events" to tell process "wpsoffice"
  repeat 100 times
   if not (exists window wanted) then return true
   delay 0.1
  end repeat
 end tell
 error "Window did not close: " & wanted
end waitForWindowClosed

on waitForCell(wanted)
 repeat 100 times
  try
   set activeData to my readCell()
   if item 1 of activeData is wanted then return true
  on error msg number num
   -- WPS can briefly detach the worksheet while dismissing a dialog.
   if num is not -1719 and num is not -1728 then error msg number num
  end try
  delay 0.1
 end repeat
 error "Cell did not become active: " & wanted
end waitForCell

on focusWPS()
 tell application "System Events" to tell process "wpsoffice"
  set frontmost to true
  repeat 50 times
   if frontmost then exit repeat
   delay 0.1
  end repeat
  if not frontmost then error "WPS did not become frontmost"
  delay 0.2
 end tell
end focusWPS

on readCell()
 tell application "System Events" to tell process "wpsoffice"
  return {value of text field 1 of splitter group 1 of splitter group 1 of front window, value of text area 1 of splitter group 1 of front window}
 end tell
end readCell

on captureWindow(outPath)
 tell application "System Events" to tell process "wpsoffice"
  set p to position of front window
  set s to size of front window
 end tell
 set regionSpec to (item 1 of p as text) & "," & (item 2 of p as text) & "," & (item 1 of s as text) & "," & (item 2 of s as text)
 do shell script "/usr/sbin/screencapture -x -R" & regionSpec & " " & quoted form of outPath
end captureWindow

on restoreClipboard(wasEmpty, savedClipboard)
 if wasEmpty then
  current application's NSPasteboard's generalPasteboard()'s clearContents()
 else
  set the clipboard to savedClipboard
 end if
end restoreClipboard

on checkLinks(wantedAsin, wantedCell, outPrefix)
 my focusWPS()
 set activeData to my readCell()
 if item 1 of activeData is not wantedCell then error "Wrong cell: " & (item 1 of activeData)
 if item 2 of activeData is not wantedAsin then error "Wrong ASIN: " & (item 2 of activeData)
 set wantedURL to "https://www.amazon.com/dp/" & wantedAsin
 tell application "System Events" to tell process "wpsoffice"
  set frontmost to true
  if not enabled of menu item "超链接..." of menu "插入" of menu bar item "插入" of menu bar 1 then error "Hyperlink command unavailable"
  click menu item "超链接..." of menu "插入" of menu bar item "插入" of menu bar 1
 end tell
 my waitForWindow("编辑超链接")
 tell application "System Events" to tell process "wpsoffice"
  set actualURL to value of text field 2 of window "编辑超链接"
  set displayedAsin to value of text field 1 of window "编辑超链接"
  if actualURL is not wantedURL or displayedAsin is not wantedAsin then error "D hyperlink mismatch"
 end tell
 my captureWindow(outPrefix & "-D-link.png")
 tell application "System Events" to tell process "wpsoffice"
  click button "取消" of group "buttonBox" of window "编辑超链接"
 end tell
 my waitForWindowClosed("编辑超链接")
 my waitForCell(wantedCell)
 tell application "System Events" to tell process "wpsoffice"
  key code 124
 end tell
 set imageCell to "E" & text 2 thru -1 of wantedCell
 my waitForCell(imageCell)
 my focusWPS()
 tell application "System Events" to tell process "wpsoffice"
  if not enabled of menu item "超链接..." of menu "插入" of menu bar item "插入" of menu bar 1 then error "Image-cell hyperlink command unavailable"
  click menu item "超链接..." of menu "插入" of menu bar item "插入" of menu bar 1
 end tell
 my waitForWindow("超链接")
 tell application "System Events" to tell process "wpsoffice"
  set eAddress to value of text field 2 of window "超链接"
  if eAddress is not "" and eAddress is not missing value then error "E has an address"
  if exists button "btnRemove" of window "超链接" then error "E has an existing hyperlink"
 end tell
 my captureWindow(outPrefix & "-E-unlinked.png")
 tell application "System Events" to tell process "wpsoffice"
  click button "取消" of group "buttonBox" of window "超链接"
 end tell
 my waitForWindowClosed("超链接")
 my waitForCell(imageCell)
 return wantedCell & tab & wantedAsin & tab & actualURL & tab & "E_UNLINKED"
end checkLinks

on run argv
 set copyPath to item 1 of argv
 set docName to item 2 of argv
 set firstAsin to item 3 of argv
 set lastAsin to item 4 of argv
 set productCount to item 5 of argv as integer
 set outPrefix to item 6 of argv
 with timeout of 45 seconds
  do shell script "/usr/bin/open -a /Applications/wpsoffice.app " & quoted form of copyPath
  my waitForWindow(docName)
  tell application "System Events" to tell process "wpsoffice"
   set frontmost to true
   delay 0.15
  end tell
  set initialData to my readCell()
  if item 1 of initialData is not "A1" or item 2 of initialData is not "自然排名" then error "Copy did not open at the original header"

  tell application "System Events" to tell process "wpsoffice"
   click menu item "排序..." of menu "数据" of menu bar item "数据" of menu bar 1
  end tell
  my waitForWindow("排序")
  tell application "System Events" to tell process "wpsoffice"
   delay 0.1
   if value of checkbox "数据包含标题(H)" of window "排序" is not 1 then error "Sort header recognition failed"
   key code 48
   key code 125
   delay 0.1
   key code 115
   key code 36
   delay 0.1
   key code 48
   key code 48
   key code 125
   delay 0.1
   key code 115
   key code 125
   key code 36
   delay 0.15
   repeat 40 times
    if exists button "确定" of group 1 of window "排序" then exit repeat
    delay 0.05
   end repeat
   click button "确定" of group 1 of window "排序"
   delay 0.2
   key code 125
   delay 0.05
  end tell
  set rankData to my readCell()
  if item 1 of rankData is not "A2" or (item 2 of rankData as integer) is not productCount then error "Descending sort failed"
  tell application "System Events" to tell process "wpsoffice"
   repeat 3 times
    key code 124
   end repeat
   delay 0.05
  end tell
  set descendingResult to my checkLinks(lastAsin, "D2", outPrefix & "-descending")
  my captureWindow(outPrefix & "-descending.png")

  tell application "System Events" to tell process "wpsoffice"
   key code 126
   repeat 30 times
    key code 124
   end repeat
   delay 0.1
  end tell
  set criteriaData to my readCell()
  if item 1 of criteriaData is not "AI1" then error "Wrong temporary criteria location"
  set clipboardWasEmpty to (count (clipboard info)) is 0
  set oldClipboard to missing value
  if not clipboardWasEmpty then set oldClipboard to the clipboard as record
  try
   set the clipboard to "ASIN" & linefeed & firstAsin
   tell application "System Events" to tell process "wpsoffice"
    keystroke "v" using command down
    delay 0.25
   end tell
   my restoreClipboard(clipboardWasEmpty, oldClipboard)
  on error msg number num
   my restoreClipboard(clipboardWasEmpty, oldClipboard)
   error msg number num
  end try
  tell application "System Events" to tell process "wpsoffice"
   if not enabled of menu item "高级筛选..." of menu 1 of menu item "筛选" of menu "数据" of menu bar item "数据" of menu bar 1 then error "Advanced filter is not enabled"
   click menu item "高级筛选..." of menu 1 of menu item "筛选" of menu "数据" of menu bar item "数据" of menu bar 1
  end tell
  my waitForWindow("高级筛选")
  tell application "System Events" to tell process "wpsoffice"
   set rangeText to "$A$1:$AG$" & (productCount + 1 as text)
   set value of text area 1 of window "高级筛选" to rangeText
   set value of text area 2 of window "高级筛选" to "$AI$1:$AI$2"
   if value of radio button 1 of group "方式" of window "高级筛选" is not 1 then error "Filter must be in place"
  end tell
  my captureWindow(outPrefix & "-filter-criteria.png")
  my focusWPS()
  tell application "System Events" to tell process "wpsoffice"
   click button "确定" of group 2 of window "高级筛选"
  end tell
  my waitForWindowClosed("高级筛选")
  my focusWPS()
  tell application "System Events" to tell process "wpsoffice"
   key code 115 using control down
   key code 126
   repeat 5 times
    key code 123
   end repeat
  end tell
  my waitForCell("A1")
  tell application "System Events" to tell process "wpsoffice"
   key code 125
  end tell
  my waitForCell("A" & (productCount + 1 as text))
  tell application "System Events" to tell process "wpsoffice"
   repeat 3 times
    key code 124
   end repeat
  end tell
  set filteredCell to "D" & (productCount + 1 as text)
  my waitForCell(filteredCell)
  set filteredResult to my checkLinks(firstAsin, filteredCell, outPrefix & "-filtered")
  my captureWindow(outPrefix & "-filtered.png")

  tell application "System Events" to tell process "wpsoffice"
   key code 13 using command down
   repeat 30 times
    delay 0.1
    if exists button "不保存" of front window then
     click button "不保存" of front window
     exit repeat
    end if
    if not (exists window docName) then exit repeat
   end repeat
   delay 0.15
   if exists window docName then error "Test copy did not close"
  end tell
  return "DESC" & tab & descendingResult & linefeed & "FILTER" & tab & filteredResult & linefeed & "CLOSED_WITHOUT_SAVE"
 end timeout
end run
