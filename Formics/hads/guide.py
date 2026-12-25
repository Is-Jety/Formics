"""The words behind the hover help and the Guide page. Data only: no Tk, no project access.

Every page, button, setting, table and number card in Formics needs an entry here, written for
someone who has never used it. tests/test_guide.py reads the source and fails when one is missing,
so nothing can be added without an explanation.

Entries are (what it is, what happens when you use it, article to read next).
"""
import re

PAGE_HELP = {
    'Home': ('What needs you, and how the project is going.',
             'Pick something from the list to see it on the right and decide. Progress and spending are below. Start here.', 'home'),
    'Overview': ('The numbers behind the current run.',
                 'For when you want more detail than Home shows: limits, requests, recent progress and recovery.', 'home'),
    'Activity': ('Everything Formics has recorded, newest first.',
                 'Each line is one event: who did it, when, and what changed. Nothing here can be edited.', 'home'),
    'Design': ('What will be built. You approve it before building starts.',
               'The lead writes proposals here. You read them, approve them or ask for changes.', 'design'),
    'Assets': ('Everything you can see or hear in the project, one by one.',
               'Folders are on the left. Click a picture to see it and to say what should be different. Open it to see its whole branch.', 'assets'),
    'Map': ('How the parts of the project connect.',
            'It shows who works for whom and which files build which idea. Click a box to see more. This never changes the project.', 'map'),
    'Tasks': ('Every file being made, and how far it is.',
              'Pick a file to see why it is waiting, who made it and what it says. Looking around changes nothing.', 'work'),
    'Verification': ('Which checks passed, and which only you can do.',
                     'A check counts only for the exact files it ran on. When files change, it is marked as old.', 'work'),
    'Resources': ('What the work has cost and which models did it.',
                  'Counts worker requests, tokens and dollars. Your chat with the lead is not included.', 'money'),
    'Console': ('The exact message Formics sent to each worker.',
                'Useful when a result looks wrong and you want to see what the worker was asked.', 'work'),
    'Reviews': ('Finished work that needs your decision.',
                'Nothing listed here is in your project yet. Approving a version is what puts it there.', 'reviews'),
    'Tools': ('Programs and connectors this project may use.',
              'Agents can only use what you allow here, and only for this project.', 'tools'),
    'Lead': ('How to connect the AI you talk to.',
             'The lead is Claude, Codex or another AI in its own app. This page has the project folder and setup details to give it.', 'lead'),
    'Connections': ('The accounts and programs that power workers.',
                    'Sign in, choose OpenCode, save a key or add another agent. Shared by all your projects.', 'connections'),
    'Settings': ('Limits and approval rules for this project.',
                 'Changes take effect when you click Save settings.', 'settings'),
    'Guide': ('How Formics works, and what everything means.',
              'Search for any word or button, or read an article from the list.', 'start'),
}

ROW = ('Something you can pick.', 'Click it to see it large, with its details and any decision beside it.', None)

# Buttons, links and tick boxes, by the words shown on them.
ITEMS = {
    'make it a program': ('Puts the finished game into a folder of its own, as a program you can start with a double click.', 'It needs neither Formics nor Godot, and works on other Windows PCs too. The folder is Finished games, beside your projects. Outside Formics the game does not run in a locked box.', 'godot'),
    'go on with these files': ('Someone changed project files without Formics: you, another AI or another program. This accepts them as they are.', 'Formics changes nothing in the folder. Your lead is told which files changed.', 'outside'),
    # Top bar and frame
    'explain': ('Turns explanations on or off.', 'While it is on, point at anything to see what it is and what clicking it does.', 'start'),
    'projects': ('Open, create or link a project.', 'Opens the project list. Nothing is created until you confirm.', 'projects'),
    'open project folder': ('Shows this project\'s files in File Explorer.', '', 'projects'),
    'linked projects': ('Other projects this one uses, such as an engine or a map generator.', 'Shows how each is doing, and lets you link or unlink one.', 'several'),
    'link a project': ('Lets this project use another one.', 'You choose it from a list. Nothing in the other project changes.', 'several'),
    'link it': ('Links the project you chose.', 'The lead can look at it and use its finished files. It can not change anything there until you allow it.', 'several'),
    'unlink': ('Stops using this project.', 'Nothing in it changes. Files that came from it stay here.', 'several'),
    'open this project': ('Switches to that project.', 'This one keeps working by itself. Come back with the list at the top.', 'several'),
    'the lead may steer it': ('Lets your lead work in that project too.', 'It can plan, start work and review there, within the limits and settings of that project. Without it the lead can only look.', 'several'),
    'open folder': ('Shows this project\'s files in File Explorer.', '', 'projects'),
    'hold view': ('Freezes the screen so it stops refreshing.', 'Only the picture is held. Work in the background carries on.', 'home'),
    'resume view': ('Lets the screen refresh again.', '', 'home'),
    'build & play': ('Builds the game and opens it.', 'Asks first. The game runs as a normal program on your PC, outside the safety sandbox.', 'play'),
    'game active': ('The game is running.', 'Close the game to use Build & Play again.', 'play'),
    'starting': ('The game is being built or opened.', '', 'play'),
    'open in its own window': ('Moves this view to a separate window.', 'Handy for a second monitor.', 'start'),
    'back': ('Goes back to where you were.', '', 'start'),
    'show me around': ('A short tour of the main pages.', '', 'start'),
    'previous': ('Shows the page before this one.', '', None),
    'next': ('Shows the page after this one.', '', None),
    'previous page': ('Shows the page before this one.', '', None),
    'next page': ('Shows the page after this one.', '', None),
    'previous bytes': ('Shows the part of the text before this one.', '', None),
    'next bytes': ('Shows the next part of the text.', '', None),
    'refresh': ('Reads the latest saved information again.', 'Changes nothing.', None),
    'cancel': ('Closes this without doing anything.', '', None),
    'close': ('Closes this.', '', None),
    'search': ('Finds matching entries.', '', None),
    'clear': ('Empties the search and filters.', '', None),
    'apply': ('Uses the filters you chose.', 'Only changes what is shown.', None),
    'copy': ('Copies this text so you can paste it elsewhere.', '', None),
    # Home
    'memory gaps': ('Shows tasks whose instructions left something out.',
                    'Long projects have more rules than fit in one message. This lists what each worker was not told. Looking changes nothing.', 'memory'),
    'run diagnostics': ('Explains the current run in detail.',
                        'Shows the stage, limits, holds and why something stopped. Good to open when a run misbehaves.', 'trouble'),
    'recover interrupted run without retrying': ('Tidies up after a run that was cut off.',
                        'Marks unfinished attempts as interrupted so you can continue. It starts no new work.', 'trouble'),
    'review and resume ready work': ('Shows what would run next, then lets you start it.', 'You confirm before any paid request is sent.', 'run'),
    'preview one attempt': ('Tries a single file on its own.', 'Shows the plan first. Other files stay paused.', 'run'),
    'recheck resume through the run gates': ('Checks once more whether the run can continue after your decision.',
                        'If automatic resume is on and nothing blocks it, the run may start.', 'run'),
    'search controller history': ('Searches everything Formics has recorded.', '', 'home'),
    'search / refresh': ('Searches the history again from the newest event.', '', 'home'),
    'older matches': ('Loads earlier results.', '', 'home'),
    'look and play': ('Shows work you can look at, play or read.', 'Pictures, sounds, pages and texts. You do not need to know code for these.', 'reviews'),
    'let the lead check code': ('Takes you to the setting that lets the lead approve code for you.', 'Look and play stays with you.', 'reviews'),
    'try it': ('Opens the project in your browser, so you can play or click through it.', 'A file that waits for your review is used in its new version. It can not reach the internet or change your files. An app that needs an address, such as one with modules, only works while Formics is open.', 'reviews'),
    'stop counting what was set aside': ('Frees money that Formics still holds for requests that ended without a price.', 'It asks you first. Look at your provider\'s bill, because it may have charged for them.', 'money'),
    # Design
    'documents': ('Shows what will be built, in words.', 'Changes that need your decision are at the top.', 'design'),
    'book': ('Shows everything you asked for, in short lines.', 'What must never happen, your wishes, decisions, and fixes that have to stay. The lead writes here, and you can too.', 'book'),
    'write something down': ('Adds a line to the project book.', 'The lead reads it, and workers get it with every file it is about.', 'book'),
    'keep it': ('Saves this line in the project book.', 'If you changed an older line, the new one takes its place. The old one stays readable under No longer counts.', 'book'),
    'change it': ('Lets you write this line again.', 'The old line stays readable under No longer counts.', 'book'),
    'take it out': ('Stops this line from counting.', 'It stays readable under No longer counts. Finished files do not change by themselves, so tell your lead if they should.', 'book'),
    'never mind': ('Goes back without saving.', '', 'book'),
    'never do': ('Something that must not happen in this project.', '', 'book'),
    'wish': ('Something you want in this project.', '', 'book'),
    'decision': ('A choice that was made and should stay that way.', '', 'book'),
    'files': ('Shows every finished file, picture and sound.', 'Files still waiting for you are marked. Pick one to see it large.', 'design'),
    'lessons': ('Short advice you can reuse in other projects.', 'The lead can suggest a lesson. Only you can save it.', 'memory'),
    'more': ('Holds detailed views that you rarely need.', 'Search old versions, look up links, or see what workers were not told.', 'design'),
    'find': ('Shows only the entries that contain these words.', 'Documents are searched by their text too.', None),
    'decline': ('Says no.', 'Nothing is applied. A note helps the lead understand why.', 'approvals'),
    'inventory': ('Looks up a design section, task or file and what is linked to it.', 'From here you can also open outputs, memory history and the file map.', 'design'),
    'search design': ('Searches every version of the design, proposals and decisions.', '', 'design'),
    'interactive graph': ('Shows the exact recorded links between design, tasks and files.', 'More detailed and more technical than the Map page.', 'map'),
    'by team': ('Shows each team with its files and helpers.', 'Lines go from the lead to its teams, and from there to the helpers of a team.', 'map'),
    'code graph': ('Shows the code itself: every part as a dot, and what uses what.', 'Only in projects where somebody made a graph with Graphify.', 'codegraph'),
    'refresh graph': ('Lets Graphify read the code again.', 'It happens on this PC, takes some seconds and costs nothing.', 'codegraph'),
    'open in browser': ("Opens Graphify's own page of this graph.", 'That page loads its drawing program from the internet. Your code stays on this PC.', 'codegraph'),
    'by idea': ('Shows each idea of your design with the files that build it.', '', 'map'),
    'open all': ('Opens every group on the map.', '', 'map'),
    'zoom in': ('Makes the picture bigger.', 'You can also turn the mouse wheel. Drag the picture to move it.', 'looks'),
    'zoom out': ('Makes the picture smaller.', 'You can also turn the mouse wheel.', 'looks'),
    'whole picture': ('Shows all of the picture again.', '', 'looks'),
    '−': ('Makes the map smaller.', 'You can also turn the mouse wheel.', 'map'),
    '+': ('Makes the map bigger.', 'You can also turn the mouse wheel.', 'map'),
    'fit all': ('Shows the whole map at once.', '', 'map'),
    'what does it touch?': ('Shows what a change of this would touch.', 'What changes with it is bright blue. What you only have to check is darker blue. This changes nothing by itself.', 'map'),
    'show everything': ('Goes back to the normal map.', 'Esc does the same.', 'map'),
    'see it on the map': ('Shows on the Map which files, assets and pictures this touches.', 'It changes nothing by itself.', 'map'),
    'tidy up': ('Puts every box back in its normal place.', 'This forgets where you dragged them. Nothing else changes.', 'map'),
    'fold all': ('Closes every group so the map is short.', '', 'map'),
    'review this': ('Opens this item in Reviews, where you decide.', '', 'reviews'),
    'open in work': ('Opens this file in the task list.', '', 'work'),
    'compare revision with current': ('Shows what changed between this version and the current one.', '', 'design'),
    'exact markdown': ('Shows the recorded text of this version, unformatted.', '', 'design'),
    'refocus': ('Centres the graph on what you typed.', 'Type a task, a file path or a design section.', 'map'),
    'follow': ('Moves the graph to this linked item.', '', 'map'),
    'refresh snapshot': ('Reads the latest saved information again.', '', 'design'),
    'memory history': ('Lists the rules and lessons Formics remembers, with their versions.', '', 'memory'),
    'outputs': ('Shows the files and media each task has produced.', '', 'work'),
    'file map': ('Lists tasks and files with their links to each other.', '', 'work'),
    'flat list': ('Shows all rows in one list instead of a tree.', '', 'work'),
    # Memory and lessons
    'new record': ('Writes a new rule or lesson for Formics to remember.', 'It can be included in instructions sent to workers.', 'memory'),
    'review selected': ('Opens the selected memory entry so you can correct it.', 'Saving makes a new version. The old one is kept.', 'memory'),
    'check unchanged': ('Confirms an entry still holds after files changed.', 'Shows what changed, then asks you.', 'memory'),
    'share lesson': ('Copies this lesson to your lesson library.', 'Only its text and title are copied.', 'memory'),
    'import lessons': ('Adds lessons from your library to this project.', 'They are advice, not rules.', 'memory'),
    'project lesson · advisory only, choose global': ('Saves this as advice rather than a rule.', '', 'memory'),
    'compare evidence': ('Shows your entry beside the files it is based on.', 'Nothing is saved until the next step.', 'memory'),
    'save new version': ('Saves this entry.', 'The earlier version stays in the history.', 'memory'),
    'remove from library': ('Deletes the lesson from your library.', 'Projects that already imported it keep their copy.', 'memory'),
    'save and use here': ('Saves the lesson to your library and uses it in this project.', '', 'memory'),
    'use in this project': ('Gives this lesson to the workers in this project as advice.', '', 'memory'),
    'discard': ('Drops the lesson the lead suggested.', 'Nothing is saved.', 'memory'),
    'save to library': ('Saves the lesson for your other projects.', 'The exact text shown is saved.', 'memory'),
    # Work
    'by progress': ('Groups files by how far they are.', 'What needs you comes first.', 'work'),
    'by team': ('Groups files by department or manager.', 'Files without a team are grouped by kind.', 'work'),
    'file': ('Shows what the file says now.', 'If it is not finished, you see the newest try.', 'work'),
    'tries': ('Shows each time a worker tried to make this file.', '', 'work'),
    'record': ('Shows the technical record.', 'Useful when you report a problem to the lead.', 'work'),
    'try this file now': ('Lets a worker try only this file.', 'Shows the model and the price first. Other files stay paused.', 'run'),
    'ask for a new version': ('Asks for a new version of this file.', 'Your request waits on the Design page for your OK. The current file stays until you accept a new one.', 'work'),
    'what can be recovered': ('Shows what could be saved from earlier tries.', 'A preview only. Nothing is restored.', 'trouble'),
    'history': ('Shows everything that was recorded about this file.', '', 'work'),
    'read the message': ('Shows exactly what the worker was asked in this try.', '', 'work'),
    'task tree': ('Shows managers and their helpers as a tree.', 'You can also add a closing note to a finished manager here.', 'managers'),
    'file links': ('Shows which files use each other.', '', 'work'),
    'check the files': ('Checks every finished file against its rules.', 'All files must be finished first. No AI is used.', 'work'),
    'it works well': ('Records that you tried it and it works.', 'Write a short note first. It counts for the files as they are now.', 'work'),
    'it has problems': ('Records that you tried it and found problems.', 'Write what went wrong first. Then tell your lead.', 'work'),
    'i am happy with it': ('Records that you like the result.', 'Write a short note first.', 'work'),
    'open it in godot': ('Starts the game briefly in Godot to see if it opens.', 'Asks first. It runs a temporary copy for up to 30 seconds.', 'play'),
    'run the playthrough': ('Runs the scripted portal test in Godot.', 'Asks first. It runs a temporary copy for up to 30 seconds.', 'play'),
    'open this file': ('Goes to this file under Work.', '', 'work'),
    'each file': ('Shows the result for every file.', '', 'work'),
    'by file': ('Shows what each file has cost.', 'Double-click a file to open it.', 'money'),
    'by model': ('Shows how each model did in this project.', 'Too slow means the model did not answer in time.', 'money'),
    'every request': ('Lists every request, newest first.', '', 'money'),
    'change the limit': ('Goes to Settings, where the spending limit is.', '', 'money'),
    'message': ('Shows what the worker was asked to do.', '', 'work'),
    'standing rules': ('Shows the rules every worker gets with its message.', '', 'work'),
    'browse hierarchy and file relationships': ('Lists tasks and files with their links to each other.', '', 'work'),
    'open tasks tree · hierarchy, filters · operator close-out note': ('Shows tasks grouped by department and manager.', '', 'work'),
    'record close-out note': ('Saves a short note on a finished manager\'s work.', 'It only adds the note.', 'managers'),
    'view file history': ('Shows recorded events about this file.', '', 'work'),
    'inspect latest worker request': ('Shows the exact message sent for this file.', '', 'work'),
    'recovery preview': ('Shows what could be recovered from stored results.', 'A preview only. Nothing is restored.', 'trouble'),
    'show snapshot': ('Goes back to the recorded list of outputs.', '', 'work'),
    'media requests': ('Pictures, sounds and other media the workers asked for.', '', 'reviews'),
    'questions': ('Questions workers have asked.', '', 'managers'),
    'stop test': ('Stops the Godot test now.', '', 'play'),
    # Reviews
    'play': ('Plays this.', 'Sounds play here in Formics. Other media opens in the program you normally use for it.', 'sounds'),
    'stop': ('Stops the sound.', '', 'sounds'),
    'not right': ('Marks this sound for the lead.', 'Then use Ask for changes. A short note helps.', 'sounds'),
    'they sound right': ('Accepts all of these sounds.', 'The lead is told. Nothing else changes.', 'sounds'),
    'change something': ('Changes a part of a picture you already chose.', 'The picture stays the example for everything else. Workers get your words together with it.', 'looks'),
    'open': ('Opens what you selected.', 'An asset opens with its whole branch. Something that waits opens where you decide it.', 'assets'),
    'all assets': ('Goes back to all assets.', '', 'assets'),
    'needs you': ('Shows only what waits for your decision.', '', 'approvals'),
    'being made': ('Shows only what is being drawn or made now.', '', 'assets'),
    'you asked': ('Shows what you wanted changed and the lead has not finished.', '', 'assets'),
    'its branch': ('Shows the history of this asset from left to right.', 'Pictures that were not chosen are dashed. You can go back to any of them.', 'assets'),
    'in the game': ('Shows pictures of the running project with this asset.', '', 'assets'),
    'sounds': ('Shows the sounds that belong to it.', '', 'assets'),
    'decide in reviews': ('Takes you to the decision that waits.', '', 'reviews'),
    'tell the lead': ('Sends your words to the lead.', 'They stay with the asset. Nothing starts by itself, unless your lead is working.', 'assets'),
    'show me other ideas': ('Asks the lead for new pictures of this.', 'They show up in its branch and in Reviews. Drawing costs a few cents.', 'assets'),
    'go back to this one': ('Makes this version count again.', 'Nothing is thrown away. The lead brings the files back in line, which can cost a little.', 'assets'),
    'use a part of it': ('Starts a note about this version.', 'Say which part you want back, for example the scarf.', 'assets'),
    'move to folder': ('Puts what you picked in another folder.', 'Pick a folder or type a new name. Files and pictures of the project stay where they are.', 'assets'),
    'move': ('Moves what you picked to this folder.', 'A folder that does not exist yet is made. You can take it back until something else changes.', 'assets'),
    'undo the move': ('Puts everything back in the folders where it was.', 'It also takes back a new folder name. It is gone as soon as another asset changes.', 'assets'),
    'name of this folder': ('What this folder is called.', 'Type another name and click Rename.', 'assets'),
    'rename': ('Gives this folder the name you typed.', 'Everything in it comes along, and so does your answer to who chooses how it looks.', 'assets'),
    'pick none': ('Forgets what you picked.', '', 'assets'),
    'fill it from this project': ('Adds the pictures you chose and the sounds that were recorded.', 'No AI model is used. Your lead can add the rest.', 'assets'),
    'you choose': ('You choose how this looks, from pictures.', 'It counts for this asset or for the whole folder.', 'assets'),
    'lead chooses': ('The lead chooses how this looks.', 'You can still look at it and ask for a change at any time.', 'assets'),
    'same as folder': ('Follows the answer of its folder.', '', 'assets'),
    'same as above': ('Follows the folder above it, or the whole project.', '', 'assets'),
    'try it on 3 first': ('Asks the lead to change three of them.', 'Then you look at them before the rest is changed.', 'assets'),
    'change all': ('Asks the lead to change everything that follows this look.', 'This can cost more than a single change. Your spending limit still counts.', 'assets'),
    'good, change the rest': ('Asks the lead to do the same with all others.', '', 'assets'),
    'not what i meant': ('Ends this try.', 'The three keep their new version until you say otherwise. Then you can write it in other words.', 'assets'),
    'fine': ('Closes this.', '', 'assets'),
    'yes, go on': ('Says that this step is right.', 'The lead may start the next step. If you wrote something, it gets that too.', 'steps'),
    'not yet': ('Says that something is not right yet.', 'Write what bothers you first, in your own words. The lead turns it into work.', 'steps'),
    'just build it': ('You agree on the idea once, and the lead decides the rest.', 'It still stops at your spending limit. You can look and say something at any time.', 'steps'),
    'show me the big steps': ('You also try each big step.', 'The rough version, the one with its look, and the end. The lead picks how things look and decides about the code.', 'steps'),
    'show me the design': ('You also choose how things look.', 'You pick from pictures of characters, objects and screens, and try each big step. The lead makes every coding decision.', 'steps'),
    'ask me about everything': ('Designs, plan changes, files and pictures wait for you.', 'Nothing gets into the project without your yes. This takes the most of your time.', 'steps'),
    'use this one': ('Chooses this picture.', 'It becomes the reference for the files that build this idea.', 'looks'),
    'none of these': ('Asks for other pictures.', 'Write in the note what should be different.', 'looks'),
    'picture': ('Shows what this code looks like when it runs.', 'The lead took the picture on this PC.', 'looks'),
    'code': ('Shows code, for people who read it.', 'You do not have to. The lead can approve these files for you: Settings, Approvals, Approve routine code.', 'reviews'),
    'approve': ('Accepts exactly what you are looking at.', 'A finished file goes into your project. A design becomes the agreed version. No worker starts from this alone, unless you turned on automatic resume.', 'approvals'),
    'ask for changes': ('Sends it back with your note.', 'Write what should change first. A file goes back to its worker, which may cost money when the run continues. A design goes back to the lead.', 'reviews'),
    'new': ('Shows the version waiting for your decision.', '', 'reviews'),
    'before': ('Shows the earlier version.', '', 'reviews'),
    'changes': ('Shows only the lines that differ.', 'Green lines were added. Red lines were removed.', 'reviews'),
    'open in design': ('Goes to this item on the Design page.', '', 'design'),
    'open in tools': ('Goes to this request on the Tools page.', '', 'tools'),
    'open media requests': ('Shows requests for pictures, sound and other media.', '', 'reviews'),
    'open questions': ('Shows the questions workers have asked.', '', 'managers'),
    'open run details': ('Shows the numbers and recovery options for this run.', '', 'trouble'),
    'open lead': ('Shows how to reach the lead.', '', 'lead'),
    'approve this version': ('Puts this exact version into your project.', 'If the file changed since, Formics stops and tells you.', 'reviews'),
    'approve all': ('Puts every file that waits in this tab into your project.', 'It lists the names and asks you once. Each file is checked by itself, and you see which ones were refused and why. Pictures and sounds are not part of it.', 'reviews'),
    'static preview': ('Shows a web page or layout as a picture, without running its code.', '', 'reviews'),
    'open in viewer': ('Opens the file in the program you normally use for it.', '', 'reviews'),
    # Media and questions
    'decline for worker': ('Says no to this media request.', 'The worker is told and carries on without it.', 'reviews'),
    'withdraw before dispatch': ('Cancels a request that has not been sent.', '', 'reviews'),
    'close as stale': ('Closes a request that no longer matters.', '', 'reviews'),
    'release path': ('Frees the file name this request was holding.', '', 'reviews'),
    'reopen for the lead': ('Gives the request back to the lead.', '', 'reviews'),
    'stage late result': ('Takes a result that arrived late and puts it in Reviews.', '', 'reviews'),
    'allow one retry': ('Lets the tool try one more time.', 'This may cost money. The price is an estimate.', 'reviews'),
    'allow one call': ('Lets the tool run once.', 'This may cost money. The result waits in Reviews.', 'reviews'),
    'answer': ('Replies to the worker\'s question.', '', 'managers'),
    'redirect': ('Sends the question to someone else in the project.', '', 'managers'),
    'withdraw': ('Closes the question.', 'The worker decides using its instructions and your note.', 'managers'),
    # Tools
    'tools': ('Shows what was asked for and what this project can use.', 'Anything that needs you is at the top.', 'tools'),
    'summary': ('Shows the main facts in plain words.', '', 'tools'),
    'exact details': ('Shows the full record, including the exact file or version.', 'This is what your OK covers.', 'tools'),
    'by hand': ('Holds hands-on tool setup.', 'You rarely need it. The lead can prepare tools for you.', 'tools'),
    'allow for this project': ('Lets this project use exactly this version.', 'Nothing is installed. Each use that starts the tool still needs its own OK.', 'tools'),
    'download to check it': ('Downloads this exact version so it can be checked.', 'A window shows the source first. Nothing in it is run, and you decide again before it is used.', 'tools'),
    'choose this one': ('Tells Formics which program you mean.', 'It is not allowed yet. You see the details first.', 'tools'),
    'i will install it': ('Tells Formics that you will run this installer yourself.', 'Formics does not start it.', 'tools'),
    'finish': ('Carries out what you already agreed to.', 'If anything changed, you are asked again.', 'tools'),
    'check the source': ('Asks GitHub for the exact version of this code.', 'Nothing is downloaded.', 'tools'),
    'allow the new version': ('Lets this project use the updated program.', '', 'tools'),
    'remove from this project': ('Stops this project from using the tool.', 'The program itself stays on your PC.', 'tools'),
    'no thanks': ('Says no to this tool.', 'Work is not marked as failed. The lead looks for another way.', 'tools'),
    'send note': ('Sends your note to the lead without deciding.', 'The request stays open.', 'tools'),
    'what this affects': ('Shows which work needs this tool and what else could work.', 'Looking changes nothing.', 'tools'),
    'look on this pc': ('Looks for programs that are already on this PC.', 'Checks the usual places and your extra folders. It runs nothing.', 'tools'),
    'add a program': ('Adds a program that Formics did not find.', 'You pick its file. It still has to be allowed for this project.', 'tools'),
    'get code from github': ('Downloads code so the AI can read it.', 'Shows the exact version and license first. Nothing in it is run.', 'tools'),
    'connect a tool server': ('Connects a tool server, such as an image maker.', 'You choose which of its tools the AI may use.', 'tools'),
    'ask servers what they can do': ('Starts each connected tool server once to list its tools.', 'Asks first. No tool is used.', 'tools'),
    'run an installer': ('Starts an installer that you pick.', 'Asks first. It runs with your permissions, so only use one you trust.', 'tools'),
    'make a code graph': ('Lets Graphify read the code of this project and draws it on the Map.', 'Graphify has to be on this PC. It costs nothing, uses no model, and does not read Godot scripts yet.', 'codegraph'),
    'open in vs code': ('Opens the project in VS Code.', 'VS Code has to be found on this PC first.', 'tools'),
    'save folders': ('Saves the extra folders to look in.', '', 'tools'),
    'add pretend checker': ('Adds a pretend checker for testing Formics.', 'It checks nothing real.', 'tools'),
    'add pretend tester': ('Adds a pretend test reporter for testing Formics.', 'It tests nothing real.', 'tools'),
    # Settings, models, connections
    'limits': ('Shows how much may be spent and how big the project may get.', '', 'settings'),
    'approvals': ('Shows what waits for you and what can go ahead without you.', '', 'approvals'),
    'models': ('Shows which AI does the work.', 'You can give each provider its own model and limits.', 'money'),
    'advanced': ('Shows settings that most projects never need.', '', 'settings'),
    'templates': ('Keeps setups you like, for use in other projects.', '', 'settings'),
    'on': ('This is turned on.', 'Click to turn it off. It counts after you save.', 'settings'),
    'off': ('This is turned off.', 'Click to turn it on. It counts after you save.', 'settings'),
    'undo changes': ('Puts back what was saved last.', '', 'settings'),
    'choose files to send': ('Lets you send a few ready files to workers yourself.', 'You see the exact messages and the price before anything is sent.', 'money'),
    'save settings': ('Saves every change on all tabs of this page.', 'It counts for this project only. While work is running, changes count from the next request on.', 'settings'),
    'load template': ('Fills this page from a saved set of settings.', 'Nothing is saved until you click Save settings.', 'settings'),
    'save as template': ('Keeps these settings so other projects can use them.', 'Type a name first.', 'settings'),
    'preview batch': ('Shows what sending the selected files would use.', 'Nothing is sent yet.', 'money'),
    'approve and send once': ('Sends these files to the workers now.', 'This can cost money. Results wait in Reviews and nothing is retried.', 'money'),
    'recheck': ('Checks all connections again.', 'Starts each program briefly to see if it is signed in.', 'connections'),
    'how to install': ('Opens the install instructions in your browser.', '', 'connections'),
    'sign in': ('Opens that program\'s own sign-in window.', 'Formics never sees your password.', 'connections'),
    'browse': ('Picks a file from your PC.', '', None),
    'use this opencode': ('Makes this the OpenCode program that Formics starts.', '', 'connections'),
    'forget': ('Stops using the chosen OpenCode program.', 'The program stays on your PC.', 'connections'),
    'save key': ('Stores the key in Windows Credential Manager.', 'It replaces any key already saved and is never shown again.', 'connections'),
    'remove': ('Removes what is saved on this row from this PC.', 'Asks first. A removed key still works until you cancel it with the provider.', 'connections'),
    'test': ('Sends one tiny request to check the connection.', 'Asks first. It may cost a fraction of a cent.', 'connections'),
    'add agent': ('Adds another AI service that workers can use.', '', 'connections'),
    # Projects
    'open a formics project': ('Opens a project by choosing its folder.', '', 'projects'),
    'create a project': ('Starts a new project.', 'Asks for a name and an empty folder, then shows what it will write.', 'projects'),
    'link an existing folder': ('Adds Formics to a folder you already have.', 'Shows every file it would add or change before doing it. Your files and history are kept.', 'projects'),
    'confirm link / create': ('Does what the preview shows.', 'This is the step that writes files.', 'projects'),
    'cancel preview': ('Drops the preview.', 'Nothing was written.', 'projects'),
    # Diagnostics
    'preview diagnostic report': ('Shows a report about the run for fixing Formics.', 'Leaves out keys, prompts and project content.', 'trouble'),
    'copy diagnostic report': ('Copies the report so you can paste it.', 'It is not sent anywhere.', 'trouble'),
    'save diagnostic report': ('Saves the report to a file you choose.', '', 'trouble'),
    'check storage': ('Counts what Formics has stored for this project and looks for damage.', 'Nothing is deleted.', 'trouble'),
    'storage details': ('Shows the full storage report.', '', 'trouble'),
}

# Settings, by their saved name. The visible label comes from run_limits.
NAMES = dict(
    spend_cap='Spending limit', request_ceiling='Requests in total', concurrency='Workers at once', attempts='Tries per file', max_files='Files in the plan',
    design_gate='Approve the design before building', visual='Show me visual work', patterns='Always show me these files', roles='Always show me work from',
    auto_requests='Send requests without asking', auto_writes='Add checked files by itself', auto_resume='Carry on after I decide',
    lead_reviews='Approve routine code', redo_reviews='Approve changes to existing code', lead_design='Edit the design', lead_plan='Change the plan', lead_looks='Choose design pictures', pictures='Take pictures of code', lead_tools='Add tools from this PC', go_ahead='Files go on during a review',
    lead_limits='Lower the limits', manager_reviews='Managers check their helpers', manager_questions='Managers answer technical questions',
    routing='How a model is chosen', depth='Layers of helpers', max_children='Helpers per manager', context='Text shown from other files',
    memory_requests='Workers can ask for missing rules', review_memory_gaps='Review files made without every rule', go_input='Longest message',
    go_output='Longest answer', go_timeout='Time per request', go_first='Wait for a first reply', go_idle='Wait during silence')
SETTINGS = {
    'auto_requests': ('Lets a run send requests to workers without asking each time.', 'Off means each batch needs your approval. The spending limit always applies.'),
    'auto_writes': ('Lets files that pass their checks go straight into the project.', 'Off sends every file to Reviews first. Visual work can still be held for you.'),
    'spend_cap': ('The most this project may spend on metered workers.', 'Work stops before a request could go over it.'),
    'concurrency': ('How many workers can run at the same time.', 'More is faster and spends faster.'),
    'depth': ('How many layers of helpers the lead can use.', '1 is workers only. 2 lets a manager split work among helpers.'),
    'max_files': ('The most files the plan can include.', 'Helper files count too. Files that were there before do not count.'),
    'max_children': ('How many helpers one manager can have in a single split.', ''),
    'attempts': ('How many times a file can be tried before it counts as failed.', 'Raising this lets failed files run again.'),
    'manager_questions': ('Lets managers answer technical questions from their helpers.', 'Creative questions still come to you. Answers use extra requests.'),
    'auto_resume': ('Carries on by itself after you decide something.', 'Only if nothing else blocks the run. This can start paid work.'),
    'memory_requests': ('Lets a worker ask for project rules it was not given.', 'Each time costs one more request.'),
    'review_memory_gaps': ('Sends a file to review when its worker was not given every rule.', ''),
    'request_ceiling': ('The most requests a run may make.', '0 lets Formics work it out from the plan.'),
    'go_input': ('The most text one OpenCode Go request may contain.', 'Counted in tokens, which are pieces of words. 0 uses the model\'s own limit.'),
    'go_output': ('The longest answer one OpenCode Go request may give.', 'Too low can cut off large files.'),
    'go_timeout': ('How long one request may take in total.', 'After this it is stopped and counted as failed.'),
    'go_first': ('How long to wait for a worker\'s first reply.', ''),
    'go_idle': ('How long a worker may go silent before it is stopped.', ''),
    'lead_limits': ('Lets the lead lower number limits, such as spending.', 'It can never raise them.'),
    'lead_reviews': ('Lets the lead approve routine code for you.', 'Pictures and sound still come to you. So do new versions of pages, styles and documents, unless Show me visual work is off.'),
    'lead_looks': ('Lets the lead choose between design pictures for you.', 'Off means that every choice waits for you in Reviews. You can still choose yourself while the lead has not.'),
    'pictures': ('Lets the lead run pages and drawings made in code to take a picture of them or record their sounds.',
                 'They run in a hidden, locked browser on this PC: no internet, no access to your files, and a time limit.'),
    'lead_plan': ('Lets the lead add files, drop files that were not started and have files made again.',
                  'More work costs more, up to your spending limit. If the lead also approves changes to existing code, it can send a file back four times for the same thing, then has to try another way. Otherwise it asks you after three remakes. It may also share the money between teams in another way, but never raise your spending limit.'),
    'redo_reviews': ('Lets the lead also approve replacements of existing code files.', 'Needs routine code review to be on. With both on, the lead keeps deciding, also after you asked for a change. Files that took several tries are marked Worth a look.'),
    'go_ahead': ('Lets a file start while your lead still checks the one it uses.', 'Faster, because workers do not wait for each other. A file is only approved after the files it uses. Now and then one has to be made again.'),
    'manager_reviews': ('Lets managers check their helpers\' code.', 'Uses extra paid requests. Needs routine code review to be on.'),
    'design_gate': ('Blocks building until you approve the design.', ''),
    'visual': ('Sends visual and interactive work to you before it is used.', ''),
    'patterns': ('Always sends matching files to you for review.', 'For example ui/* for a folder, or *.css for a file type.'),
    'roles': ('Always sends work from these roles, models or levels to you.', 'For example manager, helper or 2.'),
    'routing': ('How Formics picks a model for each file.', 'Lead choice uses the lead\'s pick. Economy prefers cheaper models. Reliability prefers ones that have done well here.'),
    'context': ('How much text from related files a worker is shown.', 'More helps it fit in, and costs more.'),
    'lead_design': ('Applies the lead\'s own design edits without asking you.', 'Drafts by other workers still need approval.'),
    'lead_tools': ('Lets the lead add programs it finds on this PC.', 'New tool servers still need you.'),
}

# Tables, by the first part of their title.
TABLES = {
    'Worker attempts': ('Each try a worker made, and how it went.', '', 'work'),
    'Supervised worker': ('Each try a worker made, and how it went.', '', 'work'),
    'Project reliability': ('How often each model succeeded in this project.', '', 'money'),
    'Usage by role and model tier': ('Requests grouped by the kind of agent and model.', '', 'money'),
    'Call ledger': ('Every request, and why that model was chosen.', '', 'money'),
    'Local resources': ('This PC and the size of the saved project data.', '', 'money'),
    'Recent activity': ('The latest recorded events.', '', 'home'),
    'Assignments': ('Every task in the plan.', 'Click a row for details. Try is how many attempts it has used.', 'work'),
    'In progress and blocked': ('Tasks that are running, stuck or failed.', 'Click a row to see why.', 'work'),
    'Assignment checks': ('Checks run on each file, before and after it was saved.', '', 'work'),
    'Project checks': ('Checks that cover the whole project.', '"Older revision" means files changed after they ran.', 'work'),
    'Detached worktrees': ('Temporary copies of the project that workers used.', '', 'work'),
    'Approval history': ('Past approvals, and whether each has been used.', 'An approval works once.', 'approvals'),
    'Assignment plan': ('Each file in the plan, its model and its state.', '', 'work'),
    'From the lead': ('What the lead wrote about finishing or running the project.', 'Formics does not run these steps for you.', 'lead'),
    'Project workflow': ('The usual order of steps in a project.', '', 'run'),
    'Worker requests': ('Every message sent to a worker.', 'Click a row to read it.', 'work'),
}

# Number cards on Home and Work.
CARDS = {
    'RUN STATUS': ('What this project is doing now. You see it on every page.',
                   'RUNNING: workers are busy. PAUSED: nothing is sent until work is resumed. NEEDS YOU: a decision is waiting. Click it to open Home.', 'run'),
    'Turn it around': ('A 3D thing. Hold the mouse button and drag to see it from every side.', 'The pictures were taken all around it, on this PC, in a locked box.', 'godot'),
    'Picture': ('A picture. Click it to see it large.', 'It fills the whole Formics window. Turn the mouse wheel to zoom, drag to move, and press Esc to close it.', 'looks'),
    'How involved': ('How much you decide in this project.', 'Click it to change it. You can do that at any time, also while work runs.', 'steps'),
    'Steps': ('Where this project is.', 'First the idea, then a rough version to try, the look, both put together, and finishing touches. White is open now, green is done, and orange waits for you.', 'steps'),
    'Kinds of work': ('Looks, mechanics, sound and so on, each with its own progress.', 'They go on side by side. You can choose pictures or change the plan while other files are being made.', 'side'),
    'Linked project': ('Another project this one uses.', 'Shows how far it is and what it has cost. On Home, click it to see more.', 'several'),
    'Progress': ('Finished files, out of all files in the plan.', '', 'work'),
    'Spent': ('Money used by metered workers, plus money set aside for requests in progress.', 'Your chat with the lead is not included.', 'money'),
    'Set aside': ('Money held for requests whose price is not known.', 'It counts towards the limit until the price arrives, or until you stop counting it for requests that ended without one.', 'money'),
    'Limit': ('The most this project may spend on workers.', 'You can change it in Settings.', 'money'),
    'Subscription requests': ('Requests sent through your Claude or Codex subscription.', 'They do not count towards the dollar limit.', 'money'),
    'Problems': ('Files that failed or are stuck.', 'Files that only wait for your review are not counted here.', 'trouble'),
    'VERIFIED TASKS': ('Files that passed their checks and are done.', '', 'work'),
    'NEEDS REVIEW': ('Decisions that are waiting.', 'Human ones are yours. Delegated ones are for the lead.', 'approvals'),
    'WORKER ATTEMPTS': ('How many times workers have been asked to do something.', '', 'work'),
    'SCRIPTED CALLS': ('Practice requests that use no real model.', '', 'work'),
    'REQUEST CAP': ('Requests used, out of the most this run may make.', '', 'money'),
    'PROJECT BUDGET': ('The budget for this project.', 'Set when you approve the plan.', 'money'),
    'TOKEN ALLOWANCE LEFT': ('How much text workers may still read and write.', '', 'money'),
    'CAP USED + HOLDS': ('Money spent, plus money set aside for requests in progress.', '', 'money'),
    'ACTIVE AGENTS': ('Workers running now, out of the most allowed.', '', 'work'),
    'PLANNED FILES': ('Files in the plan, out of the most allowed.', '', 'work'),
    'RUN': ('Whether work is running, stopped or finished.', '', 'run'),
}

# (name, title, words to search for, text). A line starting with "- " is a list item.
ARTICLES = [
    ('start', 'Start here', 'begin tutorial help first', '''Formics runs a team of AI workers for you. You talk to one AI, called the lead. The lead plans with you, hands out the work, and brings you the decisions that are yours.

This window is where you watch the work and make those decisions. You talk to the lead in its own app, such as Claude Code or Codex.

HOW TO LEARN YOUR WAY AROUND
- Click Explain at the top, the button with the i, then point at anything to see what it does.
- Press F1 while pointing at something to read more about it here.
- Click Show me around for a short tour.

YOUR FIRST PROJECT
- Click Projects at the top and create one.
- Open Lead and connect the AI you want to talk to.
- Tell it what you want to build. It writes a design, and you approve it on the Design page.
- Check Settings for the spending limit before you let it build.'''),
    ('run', 'How a project runs', 'steps process build start resume stop pause', '''1. DESIGN. The lead asks you questions and writes down what you agree on.
2. APPROVE. You approve the design. If your settings ask for it, building cannot start before this.
3. BUILD. Workers each make a file. Several can work at once.
4. CHECK. Formics tests each file as far as it can without playing the game for you.
5. REVIEW. Files that need a person wait in Reviews.
6. FINISH. The lead explains how to run the result.

You can stop at any time by telling the lead. Requests that are already running finish, and no new ones start.

If work stops for a decision, make the decision and tell the lead to continue. You can turn on Resume the run after my decisions in Settings to skip that step.'''),
    ('steps', 'Step by step', 'stages workflow order rough gray box prototype involved hands off level idea polish', '''Every project goes through the same steps. Home shows which one is open.

- IDEA: the lead says your wish back in its own words. You say yes, or what is different.
- ROUGH VERSION: the main thing works, with plain shapes. You can try early whether it is any good, before time and money go into how it looks.
- LOOK: pictures to choose from. This goes on beside the rough version.
- PUT TOGETHER: the look you chose goes into the version that works.
- FINISHING TOUCHES: sound, small effects, texts and how hard it is.

When a step is ready to look at, it is at the top of Home with a button to try it. Say Yes, go on, or write what is not right yet. You can also just tell your lead.

Small projects may skip steps. If you change your mind later, the lead opens the right step again.

HOW INVOLVED YOU WANT TO BE
- JUST BUILD IT: you agree on the idea once, and the lead decides the rest.
- SHOW ME THE BIG STEPS: you also try each version. The lead picks how things look.
- SHOW ME THE DESIGN: you also choose how things look, from pictures of characters, objects and screens. The lead makes every coding decision.
- ASK ME ABOUT EVERYTHING: designs, plan changes, files and pictures wait for you.

Each level shows you more than the one before. You choose one when you start a project. It is normal to change it later, for example when you care more about each detail: click its name on Home. It fills in the switches below it, and you can still change each switch. Your spending limit stays the same.'''),
    ('godot', 'Godot and 3D games', 'engine 3d gdscript scene play model turn', '''Formics can build games for Godot 4. Add the engine once on the Tools page. It has to be on this PC already.

Workers write the scripts, scenes and materials. 3D things are built from shapes in code, because a worker writes text and can not model by hand. Models you made or downloaded yourself can be used too when they are in the project folder.

TRY IT opens the game in a normal window. The game runs in a locked box: no internet, and no access to your files. Its saved games stay with Formics.

While you do something else the lead can check all scripts, play the game by itself and take pictures. That happens on a desktop you never see, so no window pops up and your mouse stays free. It uses your graphics card for some seconds.

On the Assets page you can drag a 3D thing to turn it around.

All of this needs the setting Take pictures of code. 

MAKE IT A PROGRAM on Home puts a finished game into its own folder, under Finished games beside your projects. It starts with a double click, without Formics and without Godot, and you can give the folder to someone else with a Windows PC. Windows may warn that it does not know the program. Its saved games are separate from those of Try it.'''),
    ('assets', 'Assets', 'characters objects trees library folders style branch versions pictures', '''An asset is one thing you can see or hear: a character, a tree, a button, a sound. The Assets page shows all of them, in folders. It stays quick with very many.

LOOKING
- Click a picture to see it on the right. Double-click it to open it.
- Find an asset by any word. Needs you, Being made and You asked show only those.

ITS BRANCH shows from left to right what was said, drawn and built. Pictures you did not choose hang below as dashed branches. Click any of them to see it large, and use Go back to this one to make it count again.

CHANGING THINGS
- Write what should be different and click Tell the lead. Your words stay with the asset.
- Hold Ctrl and click to pick several, or Shift for a whole row, and say it once for all of them.
- See it on the Map shows which files and ideas belong to an asset.

FOLDERS. Pick one asset or many, choose a folder under Move to folder or type a new name, and click Move. To give a folder another name, click the folder and use Rename. Undo the move takes back the last move or name until something else changes. This only sorts the page: the files of your project stay where they are.

WHO CHOOSES HOW IT LOOKS can be different for each folder and each asset. For example, you choose characters and the lead chooses trees.

STYLES. Assets that share a look follow the same style. When you change the style, Formics shows how many assets and files that touches and what similar work cost here before. Try it on three first.

The lead keeps this page up to date. In an older project, ask it to put everything there.'''),
    ('sounds', 'Sounds', 'music audio listen hear volume loud quiet', '''A game often makes its sounds in code, so there is no sound file to open. The lead can record them for you.

They appear in Reviews, under Look and play. Press PLAY next to each one. You do not have to play the game up to the moment where it happens.

Tick NOT RIGHT for each sound you do not like, write a short note such as "softer" or "more like rain", and click Ask for changes. If all are fine, click They sound right.

The line under each name says how long it is and how loud. That is measured. Whether it is nice, only you can say: the lead can not hear.

Recording uses the same locked window as the pictures: no internet, no access to your files. It needs the setting Take pictures of code.'''),
    ('side', 'Working side by side', 'parallel tracks departments same time while running change plan lock', '''You do not have to wait until work is finished before you talk about the next thing.

While files are being made you can:
- choose design pictures and ask for new ones,
- review files, or try them,
- write in the project book,
- change the plan: add files, drop files, or have finished files made again,
- change settings.

Running work picks up a change by itself. Only a file that is being written at that moment has to finish first.

KINDS OF WORK on Home shows looks, mechanics, sound and so on, each with its own progress. Formics sorts files by the part of the design they build, or by their team.

When pictures are being drawn and nothing else, planned files wait until the lead starts them. So asking for a picture never starts building by accident.

More workers at once only helps when their work does not depend on each other. A file that needs another file still waits for it.'''),
    ('home', 'Home', 'overview activity progress', '''HOME starts with a list of everything that needs you. Pick an item and it opens on the right. Files, pictures and sounds can be decided right there. Design changes and tool requests have a button that takes you to them. When something waits in a linked project, a button opens that project.

Below the list you can see:
- PROGRESS: how many planned files are done.
- SPENT: what it has cost, and your limit.
- PROBLEMS: files that failed or are stuck.
- LATEST: the last few things that happened.

RUN DETAILS has more numbers, and ways to recover a run that was cut off.

ACTIVITY is the full record of events. It cannot be edited, so it is a good place to find out what happened and when.'''),
    ('design', 'Design', 'proposal baseline section amendment plan', '''The design is the agreement about what gets built. It is split into sections, such as rules, art style and levels. Every change makes a new version, so nothing is lost.

The page has five tabs.

- DOCUMENTS: read the design and decide on changes to it. Anything waiting for you is at the top.
- BOOK: everything you asked for in short lines, so that nothing gets lost.
- FILES: every finished file, picture and sound, grouped by kind.
- LESSONS: advice you can reuse in other projects.
- MORE: detailed views that you rarely need, such as searching old versions.

Four kinds of documents can show up:

- A CHANGE to the design text. Approving it makes it the agreed version.
- A BASELINE, shown as "Approve the design for building". It says "build exactly this".
- A PLAN CHANGE: which files get made, made again or dropped.
- RESEARCH from a worker. It is for reading and needs no approval.

When a document has an earlier version you can switch between New, Before and Changes. "Used by" shows which files follow that part of the design.'''),
    ('book', 'The project book', 'remember wishes rules never fixes decisions changed my mind memory', '''The book remembers what you said, so you never have to say it twice. You find it on the Design page, under Book.

It holds four kinds of lines:

- NEVER DO: things that must not happen.
- WISHES: what you want.
- DECISIONS: choices that were made.
- FIXES TO KEEP: corrections to a file. Formics adds these by itself when the corrected file is accepted.

A line can be about the whole project, one part of the design, or one file. Every worker gets the lines about its file, so a fix does not disappear when the file is made again.

You do not have to fill it in. Just talk to your lead, and it writes things down.

CHANGED YOUR MIND? Tell your lead. If your new idea does not fit an older line, the lead asks which one counts. The new line takes the place of the old one, and the lead updates the design and the files. You can still read old lines under No longer counts.

If you change a line here yourself, tell your lead so it can update finished files. They do not change by themselves.'''),
    ('map', 'Map', 'graph links connections nodes ideas design', '''The map shows the whole project as a picture. In a small project you read it from left to right: the lead, the ideas in your design, the files that build each idea, and then you or the finished project.

BIG PROJECTS have the lead on top and a card for each part below, side by side, so that everything fits in the window. With teams you can choose:

- BY TEAM shows who made what: each team, its files and what it cost. Files further to the right were made by helpers of the file above them. "Straight from the lead" holds the files that belong to no team.
- BY IDEA shows the parts of your design and the files that build them.

Lines show who leads whom. Click a file and everything it needs, or that needs it, gets a light edge. Boxes stay in their place here, so dragging moves the whole map.

IDEAS have a blue-grey title. There is one box for each part of the design, so you can see everything that is planned from the first day. The box says how much of it is done. "Nothing built yet" means that no file has been planned for it. "Used in 3 files" means that files of other ideas follow it. "For the whole project" marks notes that are not a thing to build.

- Click an IDEA to read it and to open or fold its files.
- Click a FILE to see its state and what it is linked to. Pictures show on the box itself.
- Click REVIEW on a box that needs you to go straight to the decision.
- Turn the WHEEL to zoom. Drag the background to move around.
- DRAG A BOX in a small project to put it where you like. Formics remembers it. Tidy up puts everything back.

FINISHED IDEAS fold by themselves, so only one box is left. An idea opens again when something in it is made again or needs you. In a big project, ideas where nothing is happening stay folded too. What you open or fold yourself stays that way.

In a small project a file sits to the right of the files it needs. If it follows several ideas, it sits with the most particular one, and faint lines come from the others. Files that bring many ideas together, such as the main file of a game, get their own box: TIES IT TOGETHER. Files without an idea are grouped by team or kind of file.

WHAT DOES IT TOUCH? Before you change your mind, click an idea or a file and then this button. Everything the change touches is lit and the rest is dimmed. Bright blue means it changes with it. Darker blue means it uses something that changes, so often a check is enough. The list on the right says why each one is there, with the assets and pictures too. A folded idea says how many of its files are touched. Show everything or Esc brings the normal map back. The Design page, the project book and the Assets page have a button See it on the Map that opens the same view.

Green dots move along a line while a worker is making that file. An orange line means something is waiting for you. White lines belong to the box you clicked.

For every recorded link in full detail, open Design, More, Interactive graph.'''),
    ('codegraph', 'Code graph', 'graphify graph code links functions dots existing', '''Some projects have a graph of their code, made with Graphify, a free program that is not a part of Formics. Formics notices it by its folder graphify-out. To make one yourself, open Tools, By hand, Make a code graph. Then the Map has a third view, Code graph. Projects without one look as always.

- A DOT is a part of the code, such as a function or a file. The bigger it is, the more it is linked.
- A CIRCLE is a group of parts that work closely together. The lead can give the groups names that say what they do.
- Click a dot to see what it uses and what uses it. WHAT DOES IT TOUCH? lights up everything that may notice a change of it.
- FIND looks for a part or a file by name.

WHO USES IT? The lead asks the graph before it changes existing code. A worker is told which parts of its file others need. When a new version no longer has one of them, the lead sees that in the review.

WHO KEEPS IT RIGHT? Formics lets Graphify read the changed code again after every run and before the lead asks something. This happens on your PC, without a model, and costs nothing. You can also press REFRESH GRAPH.

The graph does not see links that are only made while a program runs.'''),
    ('looks', 'Design pictures', 'photo picture look option reference choose concept art svg', '''Before something is built, the lead can show you what it could look like. A worker draws a few options, and you choose one in Reviews.

- USE THIS ONE makes the picture a REFERENCE. It is attached to that idea in the design, and the workers that build it get the drawing to match.
- NONE OF THESE sends your note back to the lead, who can ask for new options. They can start from a picture you almost liked.
- You can also just tell your lead: "show me three lanterns", or "the game is good, but I do not like this design".

The options are drawings, not photos or finished art. A worker writes them as shapes, and this PC turns them into a picture.

PICTURES OF CODE show how something really looks after it is built, also when it is drawn by code. You see them in Reviews, on the Map and beside the reference. They need the setting Take pictures of code, because the code has to run for it.

If you want the lead to choose for you, turn on Choose design pictures in Settings, Approvals.'''),
    ('work', 'Work', 'tasks files states verified blocked waiting failed console verification', '''FILES lists every file being made. What needs you comes first. Pick a file to see its details, what it says and each try.

Some places use these words for how far a file is:
- READY: can start.
- WAITING: needs another file first.
- RUNNING: a worker is on it.
- BLOCKED: needs a decision, a tool or an answer.
- VERIFIED: passed its checks and is in the project.
- FAILED: used all its tries.
- CANCELLED: no longer needed, or a file it needed failed.

CHECKS shows what the PC tested and what only you can tell. Passing checks do not prove a game is fun or free of bugs. Try it, then say how it went under Only you can do.

COSTS shows what was spent, by file or by model. MESSAGES shows exactly what each worker was asked.'''),
    ('reviews', 'Reviews', 'approve pictures sound media visual decline changes', '''Work waits here when it needs a person. It is not in your project yet.

The page has two tabs. LOOK AND PLAY has everything you can judge without knowing code: pictures, sounds, pages, texts, and code that comes with a picture. CODE has the rest.

YOUR LEAD SAYS tells you in plain words what the lead would do and why. You still decide.

TRY IT opens the project in your browser with the new version in it, so you can play before you decide. It is a locked copy, and nothing in it is saved.

Pick an item on the left to see it large. Pictures show as pictures, documents as normal text and code as code. Sound opens in your own player.

If there was an earlier version, use NEW, BEFORE and CHANGES to compare them.

- APPROVE THIS VERSION: puts it in the project.
- APPROVE ALL: when two or more files wait in this tab, approves all of them after asking once. Not for pictures and sounds.
- ASK FOR CHANGES: sends a file back to its worker with your note.
- DECLINE: drops it. For a picture or sound, decline it and tell the lead what you want instead.

WITH THE LEAD lists routine code the lead is checking for you. DECIDED shows your latest decisions.

If you do not want to read code, open Settings, Approvals and turn on Approve routine code. Visual work still comes to you.'''),
    ('approvals', 'Who decides what', 'permission authority operator you lead manager', '''YOU always decide on visual and creative work, programs brought onto your PC, paid batches, and the approved design.

THE LEAD can handle routine code, design edits and local tools, but only where you turned that on in Settings.

MANAGERS can answer technical questions and check their helpers' code, if you allow it.

WORKERS decide nothing. They write files and ask when they are stuck.

Confirmation windows run on your PC, so the AI cannot click them for you.'''),
    ('tools', 'Tools', 'enroll approve complete request mcp installer blender godot comfyui', '''The easy way is to tell the lead what you need in plain words. It finds the tool and prepares a request, and you decide here.

Pick anything in the list. The panel on the right says where it stands and what happens next, and one light button does it.

THE STEPS
- ASKED: the lead, or a worker, wants a tool.
- FOUND: Formics knows which program it is. If several could fit, you pick one.
- YOUR OK: you see the exact version, source and cost, and decide.
- READY: the project can use it.

If a program on your PC is updated, it shows as CHANGED and is on hold until you allow the new version.

Code from GitHub needs two decisions: one to download and check it, and one to let the AI read it. Nothing in it is run.

BY HAND holds setup you rarely need, such as adding a program yourself. Formics never runs an installer unless you start it there.

A program that makes pictures or sound connects as a tool server. Its results wait in Reviews.'''),
    ('managers', 'Managers, helpers and departments', 'team hierarchy question', '''For bigger jobs the lead can put a MANAGER in charge of part of the work. The manager splits it among HELPERS.

A DEPARTMENT is a manager with a name, and sometimes its own budget and list of allowed tools.

Workers can ask questions. Technical ones can go to a manager if you allow it. Creative ones come to you or the lead. You can answer, send the question to someone else, or close it.'''),
    ('memory', 'Memory and lessons', 'rules requirements gaps library', '''Formics keeps the rules of your project so they are not forgotten in a long chat.

- A REQUIREMENT is a rule that work must follow.
- A LESSON is advice, such as something that went wrong before.

One message to a worker has limited room. When a rule does not fit, Formics records a MEMORY GAP and can hold that file for review.

Your LESSON LIBRARY carries advice between projects. Nothing goes into it unless you save it. You find it on the Design page under Lessons.'''),
    ('money', 'Money and limits', 'cost spend budget tokens price holds', '''The SPENDING LIMIT is the most this project may spend on metered workers. Formics stops before a request could go past it.

Before each request, Formics sets money aside. This is a HOLD. When the real cost arrives, the hold is replaced.

An answer that was cut off or could not be used still costs money when the worker program reports a price. That is part of SPENT. If a request ends and nobody reports a price, its hold stays. On the Costs page you can stop counting it after you looked at your provider's bill.

Costs are estimates from the worker program. Your provider's bill is the final word.

Workers that run on a Claude or Codex subscription do not count towards the dollar limit. You can limit their requests in Settings, Models.

Your chat with the lead uses that app's own plan and is not counted here.'''),
    ('projects', 'Projects', 'create link open folder new', '''A project is a normal folder on your PC, plus a private record that Formics keeps beside it.

Click Projects at the top to:
- OPEN a project you already have.
- CREATE a new one in an empty folder.
- LINK a folder that already has files in it.

You always see a preview first. Linking keeps your files and their history.

If a folder already has code, your lead can look through it and take the files that should change into its care. Taking a file costs nothing and changes nothing. After that it is changed and reviewed like any other file.'''),
    ('outside', 'Changing files yourself', 'outside git commit edit hand other program accept', '''You can change project files yourself, or let another AI or program do it. Formics notices it within some seconds, and Home shows which files are different.

Work waits then, because a worker should never write over something Formics does not know. Look at the list and click GO ON WITH THESE FILES. From then on the files count as they are now. Your lead is told which ones changed.

Saving the project with Git counts too, also when no file is different.

It is best to change files only while no work is running.'''),
    ('several', 'Several projects', 'linked link steer engine tool map generator other project', '''Big things can be easier as several projects. A game can use a map generator and an engine that are projects of their own. Each has its own plan, spending limit and settings.

To let one project use another, open the project that uses it. Go to the Lead page and click Linked projects, then Link a project. A link goes one way.

What a link does:
- Your lead can look at the other project: how far it is, what it costs and what waits.
- It can bring finished files of the other project into this one. They are copies. They change only in their own project, and your lead can see when a newer version is ready.
- Home shows a line for each linked project, and tells you when something there needs you.

THE LEAD MAY STEER IT is off at first. Turn it on, and the lead you talk to here can also plan, start work and review in the other project. The spending limit and the settings there still count, and everything it does there is marked in the list of events.

You can unlink a project at any time. Nothing in it changes, and files that came from it stay here.'''),
    ('lead', 'The lead', 'claude codex connect chat', '''The lead is the AI you talk to. Open the project folder in Claude Code, Codex or another app that supports MCP, and it connects by itself. Approve the "hads" tools if the app asks.

If one app runs out of usage, open the same project in another. The plan, decisions and progress are saved, so the new lead can continue.'''),
    ('connections', 'Connections', 'key account opencode sign in agent provider', '''Workers need an AI service to run on. You can use:
- CLAUDE or CODEX, through a subscription you are signed in to.
- OPENCODE GO, with a key.
- ANOTHER SERVICE that you add yourself.

Keys are kept in Windows Credential Manager. The lead can see which services are ready, but never the keys.'''),
    ('settings', 'Settings', 'options limits templates', '''Settings are for one project. Nothing changes until you click Save settings, and each setting says what it does.

You can save while work is running. Every change counts from the next request on. Requests that are already running finish as they were started.

- LIMITS: money, how many workers run at once and how big the plan may get.
- APPROVALS: what always waits for you, what can happen without asking, and what the lead may do for you.
- MODELS: how a model is chosen, with separate limits for each provider.
- ADVANCED: values that most projects never need to change.
- TEMPLATES: setups you want to use again.

GOOD PLACES TO START
- Spending limit: keep it low until you trust a project.
- Workers at once: 4 is a good middle.
- Approve routine code, under what the lead may do: turn it on if you do not want to read code.

Keys and sign-ins are on the Connections tab, because they belong to this PC and not to one project.

Save a setup you like as a template to use it in other projects.'''),
    ('play', 'Trying out a game', 'godot build test run', '''BUILD & PLAY appears for projects that Formics can build into a game. It asks first, then opens the game as a normal program.

GODOT TESTS open a temporary copy of the game for a few seconds to see if it starts. They can also run a scripted check. They run real game code on your PC, so they always ask.

Neither tells you if the game is good. Play it, then open Work, Checks, You tried it.'''),
    ('trouble', 'When something goes wrong', 'error stuck stopped failed fix broken', '''WORK STOPPED. Look at the message on Home, then look at the list of what needs you. It is usually a decision, a spending limit or a missing tool.

EVERY WORKER FAILS QUICKLY. Open Settings, Connections and click Recheck. A program may be missing or signed out.

A FILE KEEPS FAILING. Open it under Work to read the reason. You can raise Tries per file in Settings, or ask the lead to change the assignment.

"PROJECT FOLDER MISSING". The folder was moved or renamed. Move it back, or link it again from Projects.

STILL STUCK. Open Run diagnostics under Home, Run details, and use Copy diagnostic report. It leaves out keys, prompts and your content.'''),
]

# Words used in Formics, explained once.
TERMS = {
    'Agent': 'Any AI doing a job here: the lead, a manager or a worker.',
    'Amendment': 'A change to the plan after work has started.',
    'Attempt': 'One try at making a file.',
    'Baseline': 'The approved version of the design that gets built.',
    'Batch': 'A chosen group of files sent to workers together.',
    'Enrolled': 'Allowed for this project. Used for tools.',
    'Evidence': 'A saved result that shows a check really ran.',
    'Hold': 'Money set aside for a request until its real cost is known.',
    'Ledger': 'The permanent record of everything that happened in a project.',
    'MCP': 'A standard way for AI apps to connect to tools. Formics connects to your lead with it.',
    'Metered': 'Paid by use, as opposed to a subscription.',
    'Operator': 'You.',
    'Prompt': 'The message sent to an AI.',
    'Provider': 'The company or service that runs an AI model.',
    'Routing': 'Choosing which model does a job.',
    'Sandbox': 'A closed-off place to run code so it cannot touch the rest of your PC.',
    'Snapshot': 'The state of the files at one moment.',
    'Staged': 'Finished and saved, but not in the project yet.',
    'Stale': 'Out of date, because something changed since.',
    'Token': 'A piece of a word. AI use is measured in tokens.',
}


def key(caption):
    """The words on a control, without arrows, counts and read-only notes."""
    text = ' '.join(str(caption or '').split()).lower()
    text = re.sub(r'\s*\((\d+|\?)\)$', '', text)
    return text.replace(' · read-only', '').strip(' …›‹▸▾+') or text


def item(caption):
    """Help for a button, link or tick box by its words, or None."""
    k = key(caption)
    if k in ITEMS:
        return ITEMS[k]
    for start in ('preview one attempt', 'follow', 'approve all'):       # these name the file or item they act on
        if k.startswith(start+' '):
            return ITEMS[start]
    return None


def search(words):
    """[(title, kind, id)] for articles, controls, settings and terms that match every word."""
    words = str(words).lower().split()
    if not words:
        return []
    def score(kind, title, text):
        t, all_ = title.lower(), (title+' '+text).lower()
        if not all(w in all_ for w in words):
            return None
        return (not all(w in t for w in words), kind != 'article', not t.startswith(words[0]), t)
    found = []
    for kind, ident, title, text in index():
        s = score(kind, title, text)
        if s is not None:
            found.append((s, title, kind, ident))
    return [row[1:] for row in sorted(found)]


def index():
    """Every entry in the Guide: (kind, id, title, text to search)."""
    for ident, title, words, text in ARTICLES:
        yield 'article', ident, title, words+' '+text
    for k, v in ITEMS.items():
        yield 'button', k, k[:1].upper()+k[1:], v[0]+' '+v[1]
    for k, v in SETTINGS.items():
        yield 'setting', k, NAMES[k], v[0]+' '+v[1]
    for k, v in TABLES.items():
        yield 'table', k, k, v[0]+' '+v[1]
    for k, v in CARDS.items():
        yield 'number', k, k.capitalize(), v[0]+' '+v[1]
    for k, v in TERMS.items():
        yield 'word', k, k, v


def entry(kind, ident):
    """(title, text, article to read next) for one index entry."""
    title = next(t for k, i, t, _ in index() if (k, i) == (kind, ident))
    if kind == 'article':
        return title, next(a[3] for a in ARTICLES if a[0] == ident), None
    if kind == 'word':
        return title, TERMS[ident], None
    row = {'button': ITEMS, 'setting': SETTINGS, 'table': TABLES, 'number': CARDS}[kind][ident]
    return title, (row[0]+'\n\n'+row[1]).strip(), row[2] if len(row) > 2 else 'settings'
