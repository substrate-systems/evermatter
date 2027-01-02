# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.269.0](https://github.com/substrate-systems/evermatter/compare/v0.268.0...v0.269.0) (2027-01-02)


### What's new

- **Imports say how many chats came in**

  When you add an export from ChatGPT\, Claude\, Evernote or Gmail\, Evermatter now says how many chats\, notes or messages it found\, and at the end how many are in\.

- **Linked imports no longer read as damaged**

  An imported text that is linked to other pages is no longer reported as damaged while it is sound\, and an earlier false report goes away by itself\.

- **New notes no longer wait for a big import**

  A note that you save while a large import is still being worked through can now be found by its meaning soon after you save it\, not only after the whole import\.

- **Past imports now show what was saved**

  When an ended import said that a saved chat or note differs from its file\, it now compares them again\, corrects its report and removes the extra copy\.

- **A chat in two exports is kept once**

  When you import a second export that holds the same chats or emails\, Evermatter now keeps one copy of each\.

- **Less work while nothing happens**

  Evermatter uses less of your computer when it looks through all your notes every few minutes\, most of all in a large memory\.

- **Moving to the new folder names finishes**

  Moving a local install to the Evermatter folder names now finishes also when you have used file upload or download on that computer\.

- **Link a one\-line note you already have**

  Where your memory supports it\, your assistant can now add a link to an existing one\-line note\, and can turn a longer note that has links into a one\-line note\.

- **Better answers about social media**

  Ask which posts of an account did best\, what people complain about in comments\, or what a rival advertises\. On your own server that reads public pages\, your assistant now compares and counts first\.

- **Long failing pages no longer slow your computer**

  A long page that cannot be prepared for search by meaning is no longer tried again every half minute\.

- **Exports no longer skip some of your pages**

  An export now also holds pages in a folder called Models\, Secrets or Credentials\, Keynote presentations\, and key files that you keep in a folder\. Earlier exports left them out without saying so\.

- **ChatGPT hands over the file you attach**

  When you attach a file or picture in ChatGPT and want it kept\, your assistant is now told to hand over the file itself\, instead of starting an upload from a computer\.

- **A stopped pack switch says how far it came**

  When turning a pack on or off stops halfway\, your assistant can now tell you which of its skills are done and how to finish the rest\.

- **Due items follow the page that they are on**

  When a page with something due is moved\, or brought back after it was deleted\, the list of what is due shows it in the right place at once\.

- **Unfinished copies clear themselves**

  If Evermatter is stopped while it copies your records into your folder\, the unfinished copy is now removed\, and new copies keep coming\.

- **Someone who cuts in usually gets their own line**

  When a recording\'s transcript shows who is speaking\, someone who cuts in for a second or more now usually gets their own line\.

- **Your assistant reads listed names in recordings**

  Your assistant now sees the names you list when it reads a recording\, so it can work out a misheard name\, and a file brought back from storage says roughly how long it will take\.


### Features

* **media:** name voices and listed terms in recordings ([#4355](https://github.com/substrate-systems/evermatter/issues/4355)) ([70094cc](https://github.com/substrate-systems/evermatter/commit/70094ccafc8f30ba06709b8c86dc88eccd7967dc))
* **saves:** let the owner read and close a wrong save from any app ([#4673](https://github.com/substrate-systems/evermatter/issues/4673)) ([6426a9d](https://github.com/substrate-systems/evermatter/commit/6426a9dc0a8d1a4afefaf95a252af3a35304fe19))
* **saves:** store records, notes and files with the Rust core, switched off ([#4624](https://github.com/substrate-systems/evermatter/issues/4624)) ([e51ea2e](https://github.com/substrate-systems/evermatter/commit/e51ea2ec5c795d6b7c9961ec00640c8c819a1eed))
* **skills:** teach how to answer from several public pages ([#4666](https://github.com/substrate-systems/evermatter/issues/4666)) ([dd95889](https://github.com/substrate-systems/evermatter/commit/dd958895859195c83e8c445cad56112d708e1f23))


### Bug Fixes

* **chatgpt:** keep a file attached to the chat, and a pasted article ([#4682](https://github.com/substrate-systems/evermatter/issues/4682)) ([ecfde8e](https://github.com/substrate-systems/evermatter/commit/ecfde8e097ea9da537857a4a6668f36344f10211))
* **cloud:** keep a cell's log file open after its coordinator starts ([#4680](https://github.com/substrate-systems/evermatter/issues/4680)) ([7ebf66c](https://github.com/substrate-systems/evermatter/commit/7ebf66c14b7df82bd4749c93866e25f425b038ed))
* **export:** keep pages and files whose names the program also uses ([#4688](https://github.com/substrate-systems/evermatter/issues/4688)) ([5ad7467](https://github.com/substrate-systems/evermatter/commit/5ad7467557ad570bb9201700c2d33539152ed756))
* **hooks:** name only calls that the assistant has ([#4684](https://github.com/substrate-systems/evermatter/issues/4684)) ([5f7ee87](https://github.com/substrate-systems/evermatter/commit/5f7ee872ff412842f06907834cdb6d4a10d79d02))
* **imports:** settle finished imports, count their items and index new notes first ([#4690](https://github.com/substrate-systems/evermatter/issues/4690)) ([e03f6c1](https://github.com/substrate-systems/evermatter/commit/e03f6c124098635b73ed0c31d9fa1855e61ba3ee))
* **links:** keep a plain line plain when a store call links it ([#4649](https://github.com/substrate-systems/evermatter/issues/4649)) ([78b8271](https://github.com/substrate-systems/evermatter/commit/78b8271698183ee0588a22d00f7df68ace5f5fb0))
* **state:** let move-state finish after the upload helper made ~/.evermatter ([#4686](https://github.com/substrate-systems/evermatter/issues/4686)) ([1432b29](https://github.com/substrate-systems/evermatter/commit/1432b290bafb45bf15df4f3bee15d2afb7bd637c))
* **store:** end the background copy with the service and clear half copies ([#4678](https://github.com/substrate-systems/evermatter/issues/4678)) ([36da4f8](https://github.com/substrate-systems/evermatter/commit/36da4f82baf192985ba5c2cca391f852ac42febf))
* **store:** let failing pages rest and load fewer vectors around a save ([#4683](https://github.com/substrate-systems/evermatter/issues/4683)) ([713ba0d](https://github.com/substrate-systems/evermatter/commit/713ba0da8843cda04d63c2966a2759f7e5f6be4c))

Acceptance unavailable: it is turned off.


## [0.268.0](https://github.com/substrate-systems/evermatter/compare/v0.267.0...v0.268.0) (2027-01-01)


### What's new

- **Original files download on new installs**

  On a computer where Evermatter was installed or updated in the past two weeks\, downloading an original file you saved could fail\. It now works\.

- **A history says when it cannot be verified**

  When you ask how an entry changed over time\, your assistant now says if part of that history cannot be verified\, instead of calling it complete\.

- **Fewer files wait for your choice**

  Evermatter no longer asks you to choose about a file that says the same as your saved note\, and the list now tells whether the two texts match\.

- **A refused change to a record can be sent again**

  When a change to one of your records was refused for how it named the record\, your assistant can now correct the name and send the kept change again\.

- **Clearer tools in ChatGPT and Codex**

  Evermatter Cloud now gives ChatGPT and Codex clearly named tools for most requests\. New sharing rules\, table imports and connected services are not there yet\. The older ChatGPT plugin stays as it is\.

- **Saves on long pages finish sooner**

  A change to a very long page now saves faster\, and search is usually updated for the changed part only\, instead of the whole page again\.

- **Imports no longer say chats were left out**

  When you bring in chats or notes from another app\, the report now counts each one that was saved\, instead of saying it was left out\.

- **Apps without the plugin say how to add a file**

  An app without the Evermatter plugin cannot send a file from your computer\, so it now tells you that the file is not kept yet and how to add it\.

- **Imports keep running on Cloud**

  An import you start on Evermatter Cloud now keeps running after your assistant has replied\, for up to an hour\, and any app you connected can continue it from the same place\.

- **Your assistant asks before it opens pages**

  On your own server\, when you give someone lasting access to your pages\, your assistant now shows you what it would open and asks you first\.

- **A clear answer when you want to stop one app**

  Ask to stop one app on Evermatter Cloud\, and your assistant says what works\: disconnect it on Home\, where an import it already started stops within an hour\, or close the pages to all your apps\.

- **New pages are found at once**

  A page you just saved or imported now shows up near the top when your question uses its words\. While more pages are still being prepared for search\, your assistant is told how many\.

- **Waiting saves notice when their page was renamed**

  If another page takes the name of your page while a save waits first in line\, Evermatter now keeps your text and tells you\, and changes neither page\.

- **Normal speed soon after an update**

  After an update or a restart\, Evermatter answers at its usual speed much sooner\. Before\, it could stay slow for a while as it wrote out history pages that had not changed\.

- **A corrected page clears its failed save**

  When a new page was refused for a missing detail\, such as its summary\, and you saved it again with that detail\, Evermatter no longer says that the first save failed\.

- **Some sources that failed on Windows now save**

  On Windows\, some sources that an assistant sent to Evermatter were refused and could leave files behind\. They are saved now\.

- **A refused link says what would fit**

  When a link between two saved lines cannot be made\, your assistant now learns why and which links it can use instead\.

- **Your own text stays where you put it**

  Handwritten additions to Recent activity stay in place\, and if several sections match the heading you give\, Evermatter asks you to identify the right one\.

- **Find older list entries by their title**

  When you ask about a film\, book or other entry by its title\, your assistant now finds it in older lists too\, and sees the entry itself in its first look at your memory\.

- **Fewer stalls right after an update**

  After Evermatter updates\, your assistant no longer stalls on a file that is still being checked\: it answers without that file and says so\.

- **Shorter pauses during updates**

  Evermatter Cloud starts faster\, so your memory is back sooner after an update\, a backup or a move\.

- **A save keeps its text when storage is busy**

  When another program holds your storage and a save cannot finish\, Evermatter now keeps the text of that save\, so that you can recover it\.

- **More wrong saves are refused at once**

  More saves that can never work are now refused right away\, with the reason\, instead of being accepted while Evermatter is busy and failing later\.

- **The review list says when it is not complete**

  When Evermatter runs out of time while checking your memory\, the review list now shows what it found\, says that it is not complete and when to ask again\, where it could look empty before\.

- **Long Japanese and Chinese texts stay**

  When a saved video has a long description in Japanese or Chinese\, your assistant now sees the start of it up to the limit\, instead of losing the whole last paragraph\.

- **The map of a large library shows notes**

  The map of a very large library now shows notes and the links between them\, instead of staying empty\.

- **Asking before a sent file is cancelled**

  An app that asks before your assistant deletes something can now also ask before it cancels a file that you sent but have not saved yet\.

- **Short notes can link to other pages**

  Where your memory supports it\, your assistant can now link a one\-line note to related pages\, not only to where the note came from\.


### Features

* **cloud:** give ChatGPT and Codex a tool list of their own ([#4661](https://github.com/substrate-systems/evermatter/issues/4661)) ([60024b6](https://github.com/substrate-systems/evermatter/commit/60024b6f14a73d2ce9a2b227c0ac4bd7a28c4727))


### Bug Fixes

* **access:** find the cut links and hidden names of a page in one pass ([#4654](https://github.com/substrate-systems/evermatter/issues/4654)) ([411028c](https://github.com/substrate-systems/evermatter/commit/411028c1c979c46bf90d607af884ea9e8fca4f3b))
* **cellctl:** start new cells in the store on every release ([#4660](https://github.com/substrate-systems/evermatter/issues/4660)) ([7d27874](https://github.com/substrate-systems/evermatter/commit/7d2787455d060d9c95f0db69141dcb216c5dda10))
* **cloud:** run imports between requests, and refuse rules that match no app ([#4669](https://github.com/substrate-systems/evermatter/issues/4669)) ([ab8441f](https://github.com/substrate-systems/evermatter/commit/ab8441f8674f19651d929d2000f1be1215cfa57c))
* **downloads:** serve stored originals with Starlette 1.11 ([#4657](https://github.com/substrate-systems/evermatter/issues/4657)) ([13a42a1](https://github.com/substrate-systems/evermatter/commit/13a42a106dbabe33ae580dde29de534160ed12e9))
* **edits:** keep text written by hand, and say what a refused link could be ([#4655](https://github.com/substrate-systems/evermatter/issues/4655)) ([6c8ad5f](https://github.com/substrate-systems/evermatter/commit/6c8ad5f3b798018d76bcb06a424777c0c607caa4))
* **imports:** check a filed text against its committed page, not its file ([#4662](https://github.com/substrate-systems/evermatter/issues/4662)) ([be464d8](https://github.com/substrate-systems/evermatter/commit/be464d8e961695ace82fcfa47c283970561203fa))
* **links:** stop telling agents a plain observation can only cite its source ([#4645](https://github.com/substrate-systems/evermatter/issues/4645)) ([3d8c10b](https://github.com/substrate-systems/evermatter/commit/3d8c10b5c64449bc4f79162a0f802137d361158a))
* **map:** draw the notes and links of a very large library ([#4652](https://github.com/substrate-systems/evermatter/issues/4652)) ([0dfac38](https://github.com/substrate-systems/evermatter/commit/0dfac388a710850ecfdecc7c3c031f18625bca63))
* **media:** cut long texts without spaces at a character ([#4653](https://github.com/substrate-systems/evermatter/issues/4653)) ([38e1eef](https://github.com/substrate-systems/evermatter/commit/38e1eefeb4cfc006ffb817a7d766efaa6bbfac27))
* **media:** let a service stop end the whole start scan ([#4670](https://github.com/substrate-systems/evermatter/issues/4670)) ([2eae2df](https://github.com/substrate-systems/evermatter/commit/2eae2df2f71849776f236f60bcb1ac291b4db0b3))
* **recall:** show a named entry, and do not wait on an uncleared file ([#4632](https://github.com/substrate-systems/evermatter/issues/4632)) ([15e01d0](https://github.com/substrate-systems/evermatter/commit/15e01d0cee2016d88152cb8289b4234c6858b3c5))
* **records:** keep history pages that are current when the service starts ([#4672](https://github.com/substrate-systems/evermatter/issues/4672)) ([9b43f4b](https://github.com/substrate-systems/evermatter/commit/9b43f4b1329b6df4916964141a778638e37541ab))
* **replies:** show links in replies the way the page shows them ([#4677](https://github.com/substrate-systems/evermatter/issues/4677)) ([f0c55be](https://github.com/substrate-systems/evermatter/commit/f0c55be5693e64c8e29b04507f3ae34703c041b0))
* **review:** say when the review list is not complete, and keep the checks that finished ([#4659](https://github.com/substrate-systems/evermatter/issues/4659)) ([c2ccd1c](https://github.com/substrate-systems/evermatter/commit/c2ccd1cf14b0d3a93680c457e2eff3a088c39d87))
* **saves:** close a refused save by its corrected page, and save reserved sources on Windows ([#4616](https://github.com/substrate-systems/evermatter/issues/4616)) ([0a6aff5](https://github.com/substrate-systems/evermatter/commit/0a6aff58ab7a304b234bf1ca250a2a02c2fa95f7))
* **saves:** refuse a queued save whose name moved to another page ([#4495](https://github.com/substrate-systems/evermatter/issues/4495)) ([33cb3d1](https://github.com/substrate-systems/evermatter/commit/33cb3d1ee87bc743d509dcef535d48ac4f3341bf))
* **saves:** refuse wrong saves at once, and keep a save when the store is held ([#4650](https://github.com/substrate-systems/evermatter/issues/4650)) ([d0361d6](https://github.com/substrate-systems/evermatter/commit/d0361d6804f78025a4866ed95cd1ebce6f869b32))
* **search:** rank a page that waits for its vector by its words ([#4667](https://github.com/substrate-systems/evermatter/issues/4667)) ([b8aa231](https://github.com/substrate-systems/evermatter/commit/b8aa2315f889fde802905f333c5aa52a1a9df17d))
* **store:** settle held files, kept saves and interrupted moves without a person ([#4663](https://github.com/substrate-systems/evermatter/issues/4663)) ([bda9916](https://github.com/substrate-systems/evermatter/commit/bda9916be91f2cab1a2d56aa26f014ba5ae9b356))


### Performance

* **cloud:** ship the images with compiled Python bytecode ([#4664](https://github.com/substrate-systems/evermatter/issues/4664)) ([2e777dc](https://github.com/substrate-systems/evermatter/commit/2e777dcf05206d37a7cbe93372f46b2cafa62405))
* **links:** read each family of suggested links in one step ([#4635](https://github.com/substrate-systems/evermatter/issues/4635)) ([fa45690](https://github.com/substrate-systems/evermatter/commit/fa45690bc29b648c59171df844f822c66deacc38))
* **reads:** answer more recalls in the Rust engine ([#4644](https://github.com/substrate-systems/evermatter/issues/4644)) ([0b11afb](https://github.com/substrate-systems/evermatter/commit/0b11afbb6fb41bba26e5ded438d0ab78c13d97e8))
* **store:** change a long page without working through all of it again ([#4665](https://github.com/substrate-systems/evermatter/issues/4665)) ([2cfee21](https://github.com/substrate-systems/evermatter/commit/2cfee21be4d40904b3f9fa4b52a51fc47b185643))
* **text:** normalise long text in time that follows its length ([#4651](https://github.com/substrate-systems/evermatter/issues/4651)) ([73d6e98](https://github.com/substrate-systems/evermatter/commit/73d6e982e0c86d314b497823f83d4502fdebf703))

Acceptance unavailable: it is turned off.


## [0.267.0](https://github.com/substrate-systems/evermatter/compare/v0.266.1...v0.267.0) (2026-12-30)


### What's new

- **Links in another letter case now count**

  When your assistant opens a page and asks what links to it\, the list now also has links that write the page\'s place in other capital or small letters\.

- **A warning before a voucher ends**

  Show your assistant a voucher or anything else that ends on a day\, and it reminds you while there is still time to book or use it\, until you say it is used or ask it to wait until a later day\.


### Features

* **agenda:** warn a person before a voucher, a ticket or a warranty ends ([#4594](https://github.com/substrate-systems/evermatter/issues/4594)) ([4b90a66](https://github.com/substrate-systems/evermatter/commit/4b90a66a5c4eb2435454e3c5eb12b71f0da50cb4))


### Bug Fixes

* **reads:** count the links that write a page's name in another way ([#4641](https://github.com/substrate-systems/evermatter/issues/4641)) ([75c7feb](https://github.com/substrate-systems/evermatter/commit/75c7febbecb128f004aa7c720c308b67e2131318))

Acceptance unavailable: it is turned off.


## [0.266.1](https://github.com/substrate-systems/evermatter/compare/v0.266.0...v0.266.1) (2026-12-30)


### What's new

- **Public posts without a link\, on your own server**

  When you run Evermatter on your own computer with a key for the reading service\, your assistant is now told to look for public posts and comments itself\, also when you give no link\.

- **Suggested links show while it is busy**

  The list of suggested links now also opens while Evermatter is busy with other work\, and it says so when a read runs out of time\.


### Bug Fixes

* **links:** show the list of suggested links while the service is busy ([#4633](https://github.com/substrate-systems/evermatter/issues/4633)) ([7e56a77](https://github.com/substrate-systems/evermatter/commit/7e56a777739edddc988fa87599d1df63215d702a))
* **media:** lead questions about public posts to the page reader ([#4638](https://github.com/substrate-systems/evermatter/issues/4638)) ([b0a8c05](https://github.com/substrate-systems/evermatter/commit/b0a8c0514471f4278efc4a6bb6b2d2f1de7a1654))
* **rest:** describe every refusal in the REST document ([#4626](https://github.com/substrate-systems/evermatter/issues/4626)) ([1b9121f](https://github.com/substrate-systems/evermatter/commit/1b9121f3805274d2770251a472735c215122e852))

Acceptance unavailable: it is turned off.


## [0.266.0](https://github.com/substrate-systems/evermatter/compare/v0.265.0...v0.266.0) (2026-12-29)


### What's new

- **Corrections save without a prompt in Codex**

  When a line that your assistant remembered is out of date\, it can add the new one in Codex without asking you for approval\. The old line stays readable\, and the reply says which line was replaced\.

- **The latest entry of a dated list**

  Your assistant can now show the latest entry of a list that has a date field\. Before\, that question could come back without an answer\.

- **A save sent again says what happened**

  When a refused save is sent again\, your assistant now reports what became of it\. A new list that was created is no longer reported as not saved\.

- **Undo keeps to the change you name**

  When you undo a change to who may see your notes and another change was made since\, Evermatter tells you so and changes nothing\.

- **Approval problems come with their fix**

  When Evermatter cannot use the key behind your approved procedures\, it now tells you the exact command that repairs it\.

- **Notes and search stay in step**

  Once your notes are in Evermatter\'s new storage\, a save that is cut off halfway can no longer leave your notes and your search out of step\. An upgrade moves them only after a complete backup\.

- **Review items with older versions open**

  In the browser view\, a review item whose note replaced an older one now opens and shows what each version said\.

- **Your goals show while something is being saved**

  A new session on your project now shows your goals also while something else is being saved\. Before\, it sometimes started without them\.

- **One failed save no longer stops the rest**

  When a save could not get its turn on a busy computer\, Evermatter could stop answering until it was restarted\. Now only that save fails\, and everything else goes on\.

- **See when picture search was skipped**

  When there is too little memory to search by what pictures show\, you can still save pages and search their text\, and the reply says that pictures were skipped\.

- **See and read one moment of a video**

  When Evermatter runs on your own computer and your assistant opens a moment of a saved video\, it now also gets the words spoken around it\, so it can tell you what was shown and said\.

- **Vouchers are kept with their last day**

  Show your assistant a gift voucher or a ticket and it keeps what it is and its last day\, with the picture when your app can pass it on\. It keeps a password or a bank card only when you ask it to\.

- **Your own server can read public pages**

  When you run Evermatter on your own computer and give it a key for the reading service\, your assistant can read public posts\, comments\, videos and profiles\.

- **The list of suggested links answers faster**

  The list of links that your notes could use answers faster after the first time\, because Evermatter checks only the pages that changed since then\.

- **Saved videos show their description**

  When your assistant reads a long saved video\, it now also sees the description under the video and the links in it\.

- **The list of repeated names answers faster**

  Asking which people\, places or things your notes keep naming without a page of their own takes less time in a large library\.

- **Named things are found when it is busy**

  When you name something from your lists\, such as a book or a tool\, your assistant now finds it more often while your memory is slow or has just been updated\.

- **Suggestions for new pages come first**

  Suggested links and tidy\-ups for a page you just saved or changed no longer wait until Evermatter has gone through all your older pages\, and that first pass is much faster\.

- **Link a new list to one you have**

  When your assistant starts a list that refers to another one\, it can now look up how to link them first\, so the link works on the first try\.

- **Links saved with a line show on the page**

  Links you saved with a line now show when the page is read\, also for lines saved earlier\, and a linked file shows which line uses it\.

- **Whole links in search previews**

  A search preview that ends partway through a link now leaves that half link out\, as long as the words you searched for still show\.

- **Unusual characters no longer spoil a page**

  A page whose title or file name holds an unusual invisible character now keeps its type\, date and topics when you save it\.

- **Results your assistant writes get saved**

  In Claude Code\, Evermatter now reminds your assistant to save a finished report that it wrote into an ordinary folder on your computer\, even if its answer never mentions the file\.

- **Less repeated news of new categories**

  When you add a new category or kind of link\, chat apps are no longer told about it with every request\, which leaves more room in their answers for what you saved\.

- **Due lists hold only dated entries**

  Asking what is due by a certain day now shows only the entries that have a date\. Entries without one no longer fill the list\.

- **Very long recordings are found by meaning**

  Most very long recordings are now found by what was said in them\, even when you use other words than the speaker\, also those that you saved before\.

- **The map shows a large library again**

  In a large library the map of your notes could come back empty\. It now shows notes again\.

- **Clearer matches by record title**

  Title searches show more of what distinguishes matching records and still return results when one collection cannot be checked in full\.

- **A finished save says that it is saved**

  When a page\, a file or a record is saved and a later step then stops\, your assistant now hears that it is saved and does not save it a second time\.

- **Replaced pages leave your review list**

  When your assistant writes a new page to replace an older one\, the older page no longer comes back in the list of things to review\.

- **Rules keep their exceptions**

  A rule or preference that you wrote with an exception in brackets at its end now reaches your assistant with that exception\, instead of as a rule without one\.


### Features

* **capture:** ask to keep the results that a session writes itself ([#4564](https://github.com/substrate-systems/evermatter/issues/4564)) ([437fcf4](https://github.com/substrate-systems/evermatter/commit/437fcf461dc32a9e3ad71f4ce0a04641befcca2f))
* **capture:** keep vouchers whole with their last day, and let the person decide on passwords and cards ([#4610](https://github.com/substrate-systems/evermatter/issues/4610)) ([03f185b](https://github.com/substrate-systems/evermatter/commit/03f185befb73065a627bf2d791617a85914e6b60))
* **cloud:** start a new cell in the vault store ([#4606](https://github.com/substrate-systems/evermatter/issues/4606)) ([dc05048](https://github.com/substrate-systems/evermatter/commit/dc0504863568e8c21824a3d6961176db2549a25e))
* **corrections:** correct a stored line in a client that refuses marked tools ([#4628](https://github.com/substrate-systems/evermatter/issues/4628)) ([458cae1](https://github.com/substrate-systems/evermatter/commit/458cae1d283b40c9cb3cf64998be502a5b60f39c))
* **read-engine:** answer more searches, page reads and records queries in the Rust engine ([#4614](https://github.com/substrate-systems/evermatter/issues/4614)) ([7fb3926](https://github.com/substrate-systems/evermatter/commit/7fb39269a4161f5ab87a7cfd9a8aeec81cb566f6))
* **read-engine:** answer the owner's title searches in the Rust engine ([#4573](https://github.com/substrate-systems/evermatter/issues/4573)) ([fa1d1cb](https://github.com/substrate-systems/evermatter/commit/fa1d1cb6499372dffa933e2e8bdf063ed3338384))
* **reads:** compare whole recalls, and let a replay on a copy allow a switch ([#4557](https://github.com/substrate-systems/evermatter/issues/4557)) ([264b723](https://github.com/substrate-systems/evermatter/commit/264b7235b9b3d6ea9efb68d93d09f85305778c59))
* **records:** show how to link to a collection before the first call ([#4560](https://github.com/substrate-systems/evermatter/issues/4560)) ([fb4fa4e](https://github.com/substrate-systems/evermatter/commit/fb4fa4e6c53da4289e5a0d331094736f5be7e750))
* **store:** make the single store the default ([#4608](https://github.com/substrate-systems/evermatter/issues/4608)) ([98384a0](https://github.com/substrate-systems/evermatter/commit/98384a0d93b4c4a75dee19f7784a279a7691ac64))
* **videos:** give the words spoken in a moment of a saved video ([#4613](https://github.com/substrate-systems/evermatter/issues/4613)) ([5d09293](https://github.com/substrate-systems/evermatter/commit/5d092930e49ab05c2d13473b7b2b4fe2d93c0ce2))
* **web:** read public posts, comments and videos through one tool ([#4602](https://github.com/substrate-systems/evermatter/issues/4602)) ([c6002b4](https://github.com/substrate-systems/evermatter/commit/c6002b41ebadb7125c9ba812336fc80038517927))


### Bug Fixes

* **access:** say how to repair the approval key's file, and list every page that is the owner's ([#4623](https://github.com/substrate-systems/evermatter/issues/4623)) ([db08c91](https://github.com/substrate-systems/evermatter/commit/db08c91f0f722a8f7b0659f9d6900cfa28d571c8))
* **governance:** let undo take back only the change that the call names ([#4627](https://github.com/substrate-systems/evermatter/issues/4627)) ([efd64f7](https://github.com/substrate-systems/evermatter/commit/efd64f73be2f4f7446974cbf981344629853b721))
* **profiles:** show the profile at a session start while a save is running ([#4617](https://github.com/substrate-systems/evermatter/issues/4617)) ([de05d91](https://github.com/substrate-systems/evermatter/commit/de05d919416c0f3045eee469026e207dd7f0af6f))
* **read-door:** hand back a page that is released in part without marking it as withheld ([#4615](https://github.com/substrate-systems/evermatter/issues/4615)) ([780fba6](https://github.com/substrate-systems/evermatter/commit/780fba669f95fe28f7e18a8fe890f163dcbba6bc))
* **read-door:** let no commit excuse the missing receipt of a served recall ([#4618](https://github.com/substrate-systems/evermatter/issues/4618)) ([338418a](https://github.com/substrate-systems/evermatter/commit/338418a58a1e867d118af5e3332ebcab4a32f121))
* **read:** show a saved video's description beside its captions ([#4603](https://github.com/substrate-systems/evermatter/issues/4603)) ([e134a8f](https://github.com/substrate-systems/evermatter/commit/e134a8fd1e4c8dbcc94be04af0628146ec3f9233))
* **read:** show the links that the store keeps on both pages ([#4563](https://github.com/substrate-systems/evermatter/issues/4563)) ([81d000f](https://github.com/substrate-systems/evermatter/commit/81d000fcb3d022924a937ec79b4765f9507a9b3e))
* **reads:** leave undated rows out of a date filter, and open a page by the id a reply gave ([#4593](https://github.com/substrate-systems/evermatter/issues/4593)) ([3fab1ca](https://github.com/substrate-systems/evermatter/commit/3fab1ca2acf8410fc3ff586ecb62d2b9e4b96240))
* **recall:** find a written name before the pages are counted ([#4599](https://github.com/substrate-systems/evermatter/issues/4599)) ([86e06f6](https://github.com/substrate-systems/evermatter/commit/86e06f68220cddb03de9dc4adc561970b178fe70))
* **recall:** say that named rows were found when they were not read ([#4601](https://github.com/substrate-systems/evermatter/issues/4601)) ([addaef8](https://github.com/substrate-systems/evermatter/commit/addaef842baf90cf44ada3d04831380a18d566f8))
* **recall:** serve a standing line with what its author wrote after the sentence ([#4483](https://github.com/substrate-systems/evermatter/issues/4483)) ([18ecfb0](https://github.com/substrate-systems/evermatter/commit/18ecfb0519767d5f996df2b818b3f361d53d2fde))
* **recall:** tell a conversation of new vocabulary once over stateless HTTP ([#4570](https://github.com/substrate-systems/evermatter/issues/4570)) ([b5b0b4f](https://github.com/substrate-systems/evermatter/commit/b5b0b4f9aee472b2d2a5fe3a32dd1978f0042cf8))
* **review:** decide the pages of the repeated-names list in one read ([#4607](https://github.com/substrate-systems/evermatter/issues/4607)) ([d59a2a5](https://github.com/substrate-systems/evermatter/commit/d59a2a52287fe5048404efb719ceef7943ba53b4))
* **review:** measure only the changed pages for the list of suggested links ([#4611](https://github.com/substrate-systems/evermatter/issues/4611)) ([2d1ed32](https://github.com/substrate-systems/evermatter/commit/2d1ed32f9344bf4cddf6d87a6a0cfd8266bfc9c2))
* **saves:** answer a save that is sent again from what happened to it ([#4629](https://github.com/substrate-systems/evermatter/issues/4629)) ([347662f](https://github.com/substrate-systems/evermatter/commit/347662f2028ba981ded868c51a0a1cf1f43ffa78))
* **search:** find very long recordings by meaning, and show the map of a large library ([#4597](https://github.com/substrate-systems/evermatter/issues/4597)) ([131094f](https://github.com/substrate-systems/evermatter/commit/131094f375aa5aee8d55ba194910d90c54a48932))
* **search:** leave half links out of search previews ([#4524](https://github.com/substrate-systems/evermatter/issues/4524)) ([ed3f514](https://github.com/substrate-systems/evermatter/commit/ed3f514301ec3a9613be7f8b37be7542ccaa013f))
* **search:** lower the memory of picture search, and say when pictures were not searched ([#4612](https://github.com/substrate-systems/evermatter/issues/4612)) ([8360711](https://github.com/substrate-systems/evermatter/commit/8360711c4c861dd1a353506ddb04a2d5228d1a30))
* **server:** keep serving when a save cannot get the store ([#4620](https://github.com/substrate-systems/evermatter/issues/4620)) ([aa6cd31](https://github.com/substrate-systems/evermatter/commit/aa6cd31dcc6620fcfff08a58dd524d085a743d72))
* **store:** report a finished save as saved when a later step stops ([#4588](https://github.com/substrate-systems/evermatter/issues/4588)) ([bcc9960](https://github.com/substrate-systems/evermatter/commit/bcc99609d6336a334d86698f54144c15389728ee))
* **studio:** open a review item whose note has older versions ([#4625](https://github.com/substrate-systems/evermatter/issues/4625)) ([309f6d4](https://github.com/substrate-systems/evermatter/commit/309f6d4693c3965e7dc565f7a09105d6314f2184))
* **upkeep:** take changed pages first and speed up the first read of a vault ([#4604](https://github.com/substrate-systems/evermatter/issues/4604)) ([1ce5ee9](https://github.com/substrate-systems/evermatter/commit/1ce5ee99e8391baa188df51cb633222f124e8df4))
* **yaml:** refuse front matter that is nested too deeply ([#4537](https://github.com/substrate-systems/evermatter/issues/4537)) ([7ce1aff](https://github.com/substrate-systems/evermatter/commit/7ce1aff6cc2cc7c2421e741375a22c7041c08971))


### Performance

* **find:** do less path work per page in the first search after a save ([#4600](https://github.com/substrate-systems/evermatter/issues/4600)) ([875cfe6](https://github.com/substrate-systems/evermatter/commit/875cfe6b1de21a18165c80037d4ce1757356e3ec))
* **notes:** read observation, metadata and relation lines in one pass ([#4621](https://github.com/substrate-systems/evermatter/issues/4621)) ([d20a5f3](https://github.com/substrate-systems/evermatter/commit/d20a5f33071fcf3a3a71d7d33e6a80002c3cc345))

Acceptance unavailable: it is turned off.


## [0.265.0](https://github.com/substrate-systems/evermatter/compare/v0.264.0...v0.265.0) (2026-12-28)


### What's new

- **New lists and plans can be created again**

  Your assistant can create a new list or plan again in a memory that existed before the recent updates\, instead of being refused each time\.

- **Assistants fetch your saved files**

  On Evermatter Cloud\, an assistant that works on your computer can now bring a saved file back by itself\, with no sign\-in page\. In other apps you still get a link to open\.

- **Long lists can be read to the end**

  Long lists of records\, and of the kinds of pages you added yourself\, can now be read page by page to the end\, without the error that sometimes stopped them\.

- **Long pages are found by meaning**

  Most long meeting transcripts and documents are now found by what they mean\, and not only by their exact words\.

- **Corrections reach older notes**

  When your assistant corrects one line of an older note\, the correction now lands on that line instead of being refused\.

- **Statements take up to 32 categories**

  A saved statement can now carry up to 32 categories instead of 8\, and notes you wrote by hand with longer lists are now read as statements\.

- **Searches can include related kinds**

  When your assistant looks for statements of one kind\, it can now also find those of kinds you approved as related\, listed after the exact matches with the reason each was added\.

- **Searches by category show every match**

  When your assistant looks for statements of one kind\, such as your goals\, it now learns how many there are in all and can fetch the rest\, page after page\, instead of seeing only the first ones\.

- **Searches can show the next page**

  When a search finds more than fits in one answer\, your assistant now hears that more may match and can fetch the next results\, instead of taking the first few for all there is\.

- **Search suggests labels you did use**

  When your assistant looks for one kind of note and finds little\, it now hears which similar kinds you did use and how often\, so it can search again instead of guessing\.

- **A finished save is no longer put in doubt**

  When something you asked to keep was saved\, your assistant no longer adds a warning that sounds as if it might not have been\, just because older saves could not be checked at that moment\.

- **A change that was not saved stays listed**

  Evermatter keeps a save listed when it cannot confirm all your input was saved\, so you can recover any part that is missing\.

- **A refused record leaves no empty column**

  When a record that brings a new field cannot be saved\, a collection kept in Evermatter\'s own database now stays as it was\, without an empty column that nobody asked for\.

- **Fewer false alarms about failed saves**

  A save that was refused and then saved with all it said is no longer reported as lost\, and a chat that asks about something else is told to leave failed saves of other chats out of its answer\.

- **A save sent again is not listed as failed**

  When a save was cut off and your assistant sent it again at once\, it could be listed as failed although it was saved\. That no longer happens\.

- **Suggested links no longer hold up saves**

  Suggested links can now be accepted on a page that already states a link\, and accepting one no longer makes other saves wait\.

- **Older backups can be restored by number again**

  Restoring one particular backup by its number now also works with the newest version of the backup program\; before\, the answer was that the backup did not exist\.

- **Clear answer for a folder name that fails**

  A new collection is now refused\, with the reason\, when Evermatter cannot save files under its folder name\, such as one with a colon\.

- **Corrections to saved sources work again**

  You can correct a saved source again\, also when the entry that describes another saved file is out of date\.

- **Answer a new review question at once**

  When a save raises a question about your page\, your answer is now kept straight away\, and other saves no longer wait behind it\.

- **Failed files clearly say they failed**

  When a kept file cannot be fetched again\, your assistant now says that nothing was stored and asks for a fresh link\, instead of saying that it may have been saved\.

- **New collections open after a move**

  The first collection that your assistant creates after your memory moved to another computer now opens at once\, instead of staying unreadable until something else was saved\.

- **Merging folders clears empty leftovers**

  When you merge two folders that differ only in how their name is written\, the empty folders that earlier merges left behind are now listed and removed too\.

- **Merging folders keeps the right one**

  A folder merge keeps the right spelling and moves each picture with its details\, and it leaves everything in place if it finds a blocker before opening a new spelling\.

- **Moves correct links with other capitals**

  Moving a page now also corrects links that spell its folder or name with other capital letters\.

- **Names with an apostrophe stay linked**

  Renaming a page to a name with an apostrophe or a quote mark now corrects the links to it and leaves the linking pages readable\.

- **Saves go on while a collection is created**

  Creating a collection in a large vault no longer makes your other saves wait while Evermatter looks through your files\. Installing a pack that brings collections can still make them wait\.

- **Pictures land beside your notes**

  A picture that you move or upload goes into the folder that already holds your notes\, not into an empty copy of it\.

- **Items stay found after a list is renamed**

  After you rename a plan or a record list that Evermatter took over from your files\, its items are found and open as before\, instead of disappearing until each one is saved again\.

- **Repeating a link is no longer an error**

  When your assistant adds a link that an observation already has\, it now hears that the link is already there\, instead of being told that nothing was saved\.

- **Search is ready sooner after a restart**

  After a restart\, search no longer waits until Evermatter has looked through all your pages for unread pictures\. It still needs some time to load\.

- **Saving the same thing twice is not an error**

  When your assistant saves the same text or verdict for an observation again on the same day\, it now hears that nothing changed\, instead of being told that nothing was saved\.

- **Updates no longer put off by loading**

  Evermatter can update while it loads or rebuilds search\, and it tells you which work is still in the way if it has to wait\.

- **Tidying suggestions are back**

  Your assistant again gets suggestions for linking and tidying your notes\, and can tell when that work is late or has failed\.

- **A waiting save outlasts a busy moment**

  When Evermatter is too busy for a moment to finish a save that waits its turn\, it now tries that save again for a while instead of calling it failed at once\.

- **Large grey scans open**

  A large scan saved in high\-quality grey\, such as an X\-ray or an old document\, now shows in previews and when your assistant looks at it\.

- **One broken page stops no other save**

  When a page\'s header names the same property twice\, for example after an edit by hand\, your other pages can still be saved\.

- **Remote setup keeps your earlier answers**

  Setting up remote access now understands answers saved with quotes or comments\, and it changes nothing when it cannot store a new answer safely\.

- **A sharing rule stays with its folder**

  A rule that keeps a folder from others now holds when you add or remove a home for that folder\, and you are told when an exception to it moves\.

- **Ask what a video maker said**

  If you run your own server\, ask what somebody said about something\, even by nickname\: your assistant looks in what you saved and in public videos\, and links you to the minute\.

- **Fewer long stops on a busy computer**

  On a computer short of memory\, Evermatter now stands still far less often\, and a save that it refuses after a long wait keeps its text for you\.

- **Find records by name**

  Ask your assistant about something by name and it can find the matching record even if you leave out accents or apostrophes\.


### Features

* **access:** a folder rule holds when a registry gives the folder another home ([#4556](https://github.com/substrate-systems/evermatter/issues/4556)) ([6e0f867](https://github.com/substrate-systems/evermatter/commit/6e0f8672d6473bc264b539ddb3b48fa768af2b49))
* **cloud:** fetch a person's ListenBrainz plays into their Evermatter Cloud vault ([#4569](https://github.com/substrate-systems/evermatter/issues/4569)) ([7c68e5c](https://github.com/substrate-systems/evermatter/commit/7c68e5c6982c0e53b86388a7ca00db37ea4c3c07))
* **cloud:** let an assistant with a shell fetch a saved original itself ([#4579](https://github.com/substrate-systems/evermatter/issues/4579)) ([90b62c9](https://github.com/substrate-systems/evermatter/commit/90b62c928603c6fd83db0f3567c682229c4d5792))
* **cloud:** name the cells whose playlists the gateway signs for Soundiiz ([#4580](https://github.com/substrate-systems/evermatter/issues/4580)) ([1f29a87](https://github.com/substrate-systems/evermatter/commit/1f29a870c92d3c397920008030719b2f9b70f7d9))
* **recall:** find a stored row by its whole name ([#4522](https://github.com/substrate-systems/evermatter/issues/4522)) ([1fa4203](https://github.com/substrate-systems/evermatter/commit/1fa4203829e15670f89ecdc4620bafde4c9fe79b))
* **search:** complete and paged category search, 32 categories, near categories and ties ([#4379](https://github.com/substrate-systems/evermatter/issues/4379)) ([86afd10](https://github.com/substrate-systems/evermatter/commit/86afd10358d1311cea46b016143e6751f674e749))
* **videos:** answer what somebody said from saved transcripts and public videos ([#4478](https://github.com/substrate-systems/evermatter/issues/4478)) ([b4774ca](https://github.com/substrate-systems/evermatter/commit/b4774ca2ad1f1787702da84a62f1e5f4263c7486))


### Bug Fixes

* **provenance:** take no look-alike letter for the mark of an origin comment ([#4587](https://github.com/substrate-systems/evermatter/issues/4587)) ([8ba80bb](https://github.com/substrate-systems/evermatter/commit/8ba80bb34ae0c0b3bf3a57e516c91c4be61c7d64))
* **read-engine:** read registers whose fields ask for an index of their own ([#4545](https://github.com/substrate-systems/evermatter/issues/4545)) ([ebfd9d0](https://github.com/substrate-systems/evermatter/commit/ebfd9d08c85a75debc0c655659b8d3c9598ebabd))
* **reads:** keep the read engine and its door working after a passing failure ([#4584](https://github.com/substrate-systems/evermatter/issues/4584)) ([953a4ae](https://github.com/substrate-systems/evermatter/commit/953a4aedf3d9baaee061d000e141ba9e791d8432))
* **records:** create collections again in stores of an earlier release ([#4592](https://github.com/substrate-systems/evermatter/issues/4592)) ([101df6e](https://github.com/substrate-systems/evermatter/commit/101df6edd40e1d0dffb97b48c27f17bf32937e88))
* **records:** long lists can be read page by page to the end ([#4553](https://github.com/substrate-systems/evermatter/issues/4553)) ([c296ed1](https://github.com/substrate-systems/evermatter/commit/c296ed1fa2da64c9db1ac9f824a807fd387f21ef))
* **saves:** close a refused save only when a later one landed whole, and keep links, folders and upkeep right ([#4529](https://github.com/substrate-systems/evermatter/issues/4529)) ([55cfde7](https://github.com/substrate-systems/evermatter/commit/55cfde74aeccdb84c378a5b8d1d2271cc9b02a47))
* **saves:** keep a queued save through a lost lease, and let one broken page stop no other save ([#4585](https://github.com/substrate-systems/evermatter/issues/4585)) ([99a6710](https://github.com/substrate-systems/evermatter/commit/99a6710e877d29f699fbca5a8644e7339bfdffbf))
* **server:** stop the hourly look from holding the server, and keep a busy save's text ([#4576](https://github.com/substrate-systems/evermatter/issues/4576)) ([bd18c66](https://github.com/substrate-systems/evermatter/commit/bd18c669cfdae9071ac86a9664ddd918657f25f1))
* **store:** finish a rollback wherever it was stopped ([#4583](https://github.com/substrate-systems/evermatter/issues/4583)) ([6e9afa3](https://github.com/substrate-systems/evermatter/commit/6e9afa3653141a0b00bef7c118c14b40727be7e6))
* **store:** keep every byte and a way on when a move or a rollback is interrupted ([#4575](https://github.com/substrate-systems/evermatter/issues/4575)) ([5e0bd60](https://github.com/substrate-systems/evermatter/commit/5e0bd60ba0575a2b7d5265c8488152f7af5ee97f))
* **vectors:** give long pages their vectors ([#4577](https://github.com/substrate-systems/evermatter/issues/4577)) ([061a684](https://github.com/substrate-systems/evermatter/commit/061a68486b74776422bddc4621d423574e4c3fc5))


### Performance

* **recall:** release memory that nothing can use any more ([#4561](https://github.com/substrate-systems/evermatter/issues/4561)) ([94662b1](https://github.com/substrate-systems/evermatter/commit/94662b1d81b1945828726e1d68fdd75ad5ae08c4))

Acceptance unavailable: it is turned off.


## [0.264.0](https://github.com/substrate-systems/evermatter/compare/v0.263.0...v0.264.0) (2026-12-28)


### What's new

- **One damaged note holds no files back**

  Photos\, recordings and other files now reach your online storage even when an unrelated note\, or one you deleted\, is damaged\.

- **Slow moments no longer sign you out**

  Your apps now stay signed in to Evermatter when it is slow or cannot reach an app maker\'s website for a moment\.

- **Archived video pictures survive a restore**

  After you restore or move your memory without its media archive settings\, a cleanup no longer deletes the saved pictures and text of your archived videos\.

- **Removing a saved entry takes fewer tries**

  When you ask your assistant to take back a saved entry\, it now learns at once how to remove it from that list\, instead of being turned down a few times first\.

- **A note you have can replace an older one**

  When a newer note already has the right answer\, your assistant can mark the older one as replaced by it\, instead of writing a third note\.

- **Notes and measurements save more easily**

  You can save a page as a note and get guidance on how to enter rates such as monthly prices\. Everyday health readings now accept their usual units\.

- **A new item no longer replaces a corrected one**

  When you correct the name of an item in a list and later add several items at once\, a new item with the old name no longer overwrites the one you corrected\.

- **Totals say when a value is not a number**

  A direct total or average of a column no longer counts a time such as 1\:30\:00 as 1\, and your assistant is told when values in that column are not plain numbers\.

- **Your preferences work from the first start**

  After you install Evermatter on existing notes\, or move or restore them\, your assistant now uses your recorded preferences without waiting for you to save something first\.

- **See when an audit finished**

  Ask your assistant for audit counts to see which checks finished\, which still have unknown counts\, and when the last full audit ran\.

- **Less strain on your computer**

  Evermatter on a Linux computer now uses less of the processor each time an app connected to it asks for something\.

- **Memory answers in time\, or says it could not**

  When looking something up in your memory takes too long\, your assistant now gets a clear answer that memory was not checked in time\, instead of a failed call\.

- **Uploaded files can wait**

  Evermatter can retry busy uploads until the stated deadline and keep files from refused saves available for you to finish later\.

- **Pages with an odd link open quickly**

  An app that may see only part of your memory now opens a page with many spaces inside a link at once\, instead of waiting for a long time\.

- **Lists open after a short interruption**

  When a busy computer interrupts Evermatter for a moment\, reading your lists now goes on\, instead of being refused for several seconds\.

- **Limited apps recall sooner after a save**

  An app that may see only part of your memory now waits less for its answer when it asks right after something was saved\.

- **Faster record searches and overviews**

  Your assistant can search your records and list your collections more quickly\.

- **Very large lists take the next save**

  In a very large list of records\, your assistant can save the next change soon after the last one\, instead of being told that the list is busy and to try again\.

- **Less waiting while a record is saved**

  When access to your notes depends on what they cite\, saving a record now holds up everyone else for a shorter time\.

- **Evermatter works out how old someone is**

  Tell your assistant when a person or an animal was born\, even roughly\, and Evermatter keeps the date and gives the right age each time you ask\.

- **Odd headings no longer stall a page**

  A page with a very long run of spaces inside a heading now saves and opens as quickly as any other page\, instead of leaving your memory waiting\.

- **Saving a video again gets its comments**

  If the comments of a saved video could not be read\, saving the video again right away now tries them again\.


### Features

* **cloud:** hand a playlist to Soundiiz from Evermatter Cloud ([#4567](https://github.com/substrate-systems/evermatter/issues/4567)) ([4f34f59](https://github.com/substrate-systems/evermatter/commit/4f34f59f574673440c112a44ddee9364215fe397))
* **entities:** keep birth and death dates and work out the age ([#4491](https://github.com/substrate-systems/evermatter/issues/4491)) ([7e98108](https://github.com/substrate-systems/evermatter/commit/7e981088e1e86fb9136b666e2a6023fac4d1844d))
* **reads:** answer a page read that asks for its links in the engine ([#4566](https://github.com/substrate-systems/evermatter/issues/4566)) ([df87d64](https://github.com/substrate-systems/evermatter/commit/df87d6466c6ab82ace531f1e47ce2aec95d64e19))
* **recall:** answer at the deadline, or say that memory was not checked ([#4520](https://github.com/substrate-systems/evermatter/issues/4520)) ([10091e6](https://github.com/substrate-systems/evermatter/commit/10091e6f8e4e19b3aee58dce136c2da8c7609dac))
* **saves:** finish an uploaded file when the store is free, and keep the files of a refused save ([#4504](https://github.com/substrate-systems/evermatter/issues/4504)) ([3c483a6](https://github.com/substrate-systems/evermatter/commit/3c483a6f3f3610ba494f0ca7ae8ed971f2f1e008))
* **saves:** let an existing note replace an older one, and ship everyday health units ([#4519](https://github.com/substrate-systems/evermatter/issues/4519)) ([5c1e37c](https://github.com/substrate-systems/evermatter/commit/5c1e37cf3b1939fc4d7456ebe7eca9ffe2e49fc6))
* **store:** prepare the single store as the default ([#4571](https://github.com/substrate-systems/evermatter/issues/4571)) ([7408c4c](https://github.com/substrate-systems/evermatter/commit/7408c4cb532b6df18ee537c3916c280bfd3a6199))


### Bug Fixes

* **access:** judge a link with a long run of spaces in one pass ([#4551](https://github.com/substrate-systems/evermatter/issues/4551)) ([de5d9a1](https://github.com/substrate-systems/evermatter/commit/de5d9a1dfa52bc9fac71ff1a879ce8e07c1a26ac))
* **access:** one uniform answer for a page that is not available ([#4565](https://github.com/substrate-systems/evermatter/issues/4565)) ([3f62169](https://github.com/substrate-systems/evermatter/commit/3f621699eed4509b04179dc79c8368a356d4102c))
* **audit:** distinguish unfinished checks from clean results ([#4498](https://github.com/substrate-systems/evermatter/issues/4498)) ([1a47e31](https://github.com/substrate-systems/evermatter/commit/1a47e3163da97aa605e3175843a53c2838cebfa9))
* **auth:** keep an app signed in when its public document cannot be read ([#4558](https://github.com/substrate-systems/evermatter/issues/4558)) ([1a7752d](https://github.com/substrate-systems/evermatter/commit/1a7752da81c31d04a11e2010311a43995a9be224))
* **auth:** limit fetches of the signing key set ([#4555](https://github.com/substrate-systems/evermatter/issues/4555)) ([0b33947](https://github.com/substrate-systems/evermatter/commit/0b339473eac65bec12bf5be1b76b05d45487edf4))
* **cli:** print and draw saved text as text only ([#4542](https://github.com/substrate-systems/evermatter/issues/4542)) ([e1ad43c](https://github.com/substrate-systems/evermatter/commit/e1ad43cc60e960690e965bf369a3eb716cede5c5))
* **graph:** build the first link graph without waiting for a save ([#4472](https://github.com/substrate-systems/evermatter/issues/4472)) ([a3bfbec](https://github.com/substrate-systems/evermatter/commit/a3bfbecf8d02afcffd1cbb9f82255ebee29519f3))
* **markdown:** read a heading with a long run of spaces in one pass ([#4544](https://github.com/substrate-systems/evermatter/issues/4544)) ([1a8808e](https://github.com/substrate-systems/evermatter/commit/1a8808e37dec489e9c266560fcf83ad201ed14c9))
* **media:** a broken note that names no original no longer blocks the media store ([#4536](https://github.com/substrate-systems/evermatter/issues/4536)) ([15b4b06](https://github.com/substrate-systems/evermatter/commit/15b4b06265c3839ec3d2fbe16782ff86a3e1b5eb))
* **media:** finish the follow-ups of the saved-file repairs ([#4514](https://github.com/substrate-systems/evermatter/issues/4514)) ([7bdf981](https://github.com/substrate-systems/evermatter/commit/7bdf9814922f5dcb8b121461db299ba39910c4c4))
* **media:** refresh a kept file's due item when its text is read ([#4559](https://github.com/substrate-systems/evermatter/issues/4559)) ([2548535](https://github.com/substrate-systems/evermatter/commit/2548535cac30b74cdce6b8689f603d3ed9357259))
* **records:** refuse totals over text, and keep a corrected item in a bulk save ([#4552](https://github.com/substrate-systems/evermatter/issues/4552)) ([1a89702](https://github.com/substrate-systems/evermatter/commit/1a89702d20b1d20f1360b30f5f666e4089ce703e))
* **store:** answer reads after a lease renewal whose reply was lost ([#4562](https://github.com/substrate-systems/evermatter/issues/4562)) ([c4e8cd4](https://github.com/substrate-systems/evermatter/commit/c4e8cd4d7e4842984d39e02458738c2128012016))


### Performance

* **auth:** read stored sign-ins without a spinning kernel thread ([#4568](https://github.com/substrate-systems/evermatter/issues/4568)) ([072783b](https://github.com/substrate-systems/evermatter/commit/072783b72ac41aa75009bea8503258202a4bb594))
* **recall:** let a reading of the vault end with its request ([#4539](https://github.com/substrate-systems/evermatter/issues/4539)) ([ddb3f62](https://github.com/substrate-systems/evermatter/commit/ddb3f6274422833290de64ed6354665db0777d17))
* **store:** do less repeated work in restricted reads, record saves and the start ([#4531](https://github.com/substrate-systems/evermatter/issues/4531)) ([556715b](https://github.com/substrate-systems/evermatter/commit/556715b7a0b600334bf331be5b1bb63007f9b2ae))

Acceptance unavailable: it is turned off.


## [0.263.0](https://github.com/substrate-systems/evermatter/compare/v0.262.0...v0.263.0) (2026-12-27)


### What's new

- **Sources stay linked when a vault moves**

  Rearranging the folders of a vault now also keeps a source or a piece of evidence that a page names by its plain file path\.

- **Links to missing pages stay visible**

  If you have set who may see which pages\, the properties of your own pages also show a link that leads to a page or file that does not exist\.

- **Plan and record edits work beside privacy rules**

  In a vault with privacy rules\, changing a plan item or a record that your assistant has just looked up no longer fails as out of date\.

- **A restored backup always opens**

  A backup that was taken while Evermatter was still copying your collections now opens after you restore it\, instead of refusing to start\.

- **Search results open right away**

  When your assistant finds one of the pages Evermatter keeps for you\, it can now open it straight away\, even just after a restart\.

- **New lists link to the right batch**

  When your assistant starts a new list\, such as readings for each batch\, it can now link every entry to the right batch even when two details together identify that batch\.

- **Pasted pictures keep their meaning**

  When you paste a picture in Claude Code or Codex with the Evermatter Cloud plugin\, your assistant is now asked to keep it and to save what it means\, such as who is in it and why you showed it\.

- **Fewer repeated goals in your profile**

  Before your assistant adds a goal or preference to your profile\, it now sees the ones already there and can change one instead of adding it twice\.

- **Save reminders no longer repeat the answer**

  When Evermatter reminds your assistant to save after it has answered you\, the assistant now closes with one short line instead of a second answer\.

- **Saved files stay settled**

  Your assistant no longer asks again about a file that it already saved\, also when it saw only the start of the answer to that save\.

- **A full list still opens**

  A list kept as files in a folder now says when the folder is full and saves nothing\, instead of taking one more row and then not opening at all\.

- **Earlier text with links comes back**

  You can now see and restore an earlier version of a note that links to other notes\. Before\, some of your notes showed no earlier version at all\.

- **New conversations start sooner**

  A new conversation gets its list of due items sooner\, most of all when you keep many pages and have rules about who may see them\.

- **Saves right after a restart are kept**

  If a save comes while Evermatter is still starting\, your text is now set aside more reliably\, and a waiting edit can be finished later without writing it again\.

- **Find row links that lead nowhere**

  Ask for a vault health check to see which row links lead nowhere and where the check could not verify a link\.

- **Recall puts the page you ask about first**

  When your message held a name with an ending\, such as \"Anna\'s\"\, recall could put unrelated pages with that name in their title first\. It no longer does\.

- **Imports keep to what an agent may open**

  When a limited agent imports a folder\, the files it cannot open stay out of its import\, and they stay ready for your own import of the same folder\.

- **Closed folders stay out of every list**

  A folder that you close no longer shows up in suggestions\, checks or overviews\, also when you close it after your assistant has read it\.

- **Moved pages show their earlier versions**

  Your assistant can read the earlier versions of a page again after the page has moved\. They were kept all along\, but the answer left them out\.

- **Folders with many small files import**

  Importing a folder with hundreds of small files now finishes on computers that limit how many files can be open at once\, instead of failing whole\.

- **An app with read access only reads**

  When you newly connect an app with permission to read only\, it can look things up but cannot save or change anything\; apps that you connected before stay as they are\.

- **On your computer\, only you open a hidden folder**

  When you run Evermatter yourself\, your assistant can hide a folder or protect it from changes\, and only you open it again\, by hand or on the command line\.

- **Sharing rules treat file and page as one**

  When you limit who can see a saved item\, the file and the page that describes it now follow the same rule\.

- **A deleted page leaves no date behind**

  Right after you delete a page or take a project off your list\, your assistant\'s next look at your memory no longer shows that page\'s date or that project\.

- **Recall says when it may be behind**

  Right after a save\, a recall can miss it or show a page as it was before\. The reply now always says so\, also when it is short or has other limits to tell\.

- **More complete checks before switching**

  You can see how many reads the service could not fully check before a switch to the new reader\.

- **Fuller recalls during background work**

  Recalls run out of time less often while Evermatter refreshes pages in the background\.

- **Updates finish sooner on a busy disk**

  An update of an installed Evermatter no longer waits for the disk once for every file of its launcher\, so it finishes sooner on a busy computer\.

- **Keep saving after adding a connection**

  When Evermatter can tell that no page uses a new kind of link\, you can keep saving notes without waiting for it to reread every page\.

- **Uploads say when a kind is missing**

  When you upload a file without saying what it is\, the reply now tells you\, so your assistant can sort it for you\.

- **See the first page of a saved PDF**

  Your assistant can now show you the first page of a PDF you saved\, and\, on your own server\, a page it builds for you can play your saved sound and video\.

- **Setup and saving work on Windows**

  On a Windows computer\, setting up Evermatter now finishes\, and saving a note no longer waits until you ask for something else\.

- **Longer instructions for saving**

  When your instructions for what to save are too long to show in full\, your assistant now gets directions to read them\.

- **A replaced note keeps its topics**

  When a newer note replaces an older one\, it now keeps the older note\'s topics\, and your assistant can give it new ones\.

- **Prices and health labels save first time**

  A price in euros\, dollars or most other currencies\, a health label on a new list\, and a to\-do you finish now save on the first try\.

- **Lists by category leave out index pages**

  When you list what you saved under one category\, lines from index and log pages no longer appear in the list or its total\.

- **An unusual archive names its format**

  When an archive is packed in an unusual compression format\, Evermatter now names that format\, so you can pack the files again as an ordinary zip\.

- **Your own service answers your own computer**

  When Evermatter runs on your computer without sign\-in\, it answers only requests sent to that computer\'s own address\, and an app connects with the key that you set\.


### Features

* **cloud:** move one named cell into the vault store ([#4515](https://github.com/substrate-systems/evermatter/issues/4515)) ([1890e48](https://github.com/substrate-systems/evermatter/commit/1890e4854a0986aee4a288be5d2250865dd69de8))
* **cloud:** release the store move of a Cloud cell that the operator names ([#4505](https://github.com/substrate-systems/evermatter/issues/4505)) ([30c1f3e](https://github.com/substrate-systems/evermatter/commit/30c1f3e3b9c38624f208d2b1da0619163d47636d))
* **media:** preview a stored PDF, play recordings in a page, and filter by a Source's kind ([#4487](https://github.com/substrate-systems/evermatter/issues/4487)) ([47fa474](https://github.com/substrate-systems/evermatter/commit/47fa474a60eee6112c79389dc2a6ecff017e85e7))
* **read:** answer more recalls and record reads in the engine, and say when a recall may be behind ([#4506](https://github.com/substrate-systems/evermatter/issues/4506)) ([c25059d](https://github.com/substrate-systems/evermatter/commit/c25059d80aeb57c260ae56ddee23173d183278e7))
* **records:** report links between rows that lead nowhere ([#4503](https://github.com/substrate-systems/evermatter/issues/4503)) ([35f4ca1](https://github.com/substrate-systems/evermatter/commit/35f4ca13ebc5d1bf26e2231f575cbbccb32c4b7a))
* show the goals that stand there, ask to keep pasted pictures, and end held turns in one line ([#4518](https://github.com/substrate-systems/evermatter/issues/4518)) ([f2371a9](https://github.com/substrate-systems/evermatter/commit/f2371a918c32beadcba07084defe854a8e0a59f6))


### Bug Fixes

* **access:** a decision on a set of pages asks each page's name too ([#4517](https://github.com/substrate-systems/evermatter/issues/4517)) ([8da77d1](https://github.com/substrate-systems/evermatter/commit/8da77d133b462ba809a43caf28c5554a89960b06))
* **access:** give a stored file and its page one decision ([#4501](https://github.com/substrate-systems/evermatter/issues/4501)) ([c777295](https://github.com/substrate-systems/evermatter/commit/c777295b02a8f289f3ec1bcba20603d173f047a8))
* **access:** leave a closed folder out of every reply ([#4485](https://github.com/substrate-systems/evermatter/issues/4485)) ([41efb87](https://github.com/substrate-systems/evermatter/commit/41efb871c88fc2cc915f06d2c3b35e265db7140f))
* **access:** one answer for a withheld page, and the owner's own reads and moves stay whole ([#4526](https://github.com/substrate-systems/evermatter/issues/4526)) ([d1d483b](https://github.com/substrate-systems/evermatter/commit/d1d483b556d063af95c82c1c5c5f914ee250a6cd))
* **access:** the owner alone opens a folder, and a read-only sign-in only reads ([#4494](https://github.com/substrate-systems/evermatter/issues/4494)) ([b27cf87](https://github.com/substrate-systems/evermatter/commit/b27cf8766464669ad28321083aff239d857ffb31))
* **adoption:** import large folders within the open-file limit ([#4502](https://github.com/substrate-systems/evermatter/issues/4502)) ([06646de](https://github.com/substrate-systems/evermatter/commit/06646de32663f8370360e538ac91581aa005b184))
* **cloud:** check the store in every cell backup, and make a failed store attempt safe to repeat ([#4507](https://github.com/substrate-systems/evermatter/issues/4507)) ([d1ab5e8](https://github.com/substrate-systems/evermatter/commit/d1ab5e81a8133188429908c4285c19e8401386df))
* **cloud:** refuse the default-route interface for the K3s API firewall rule ([#4513](https://github.com/substrate-systems/evermatter/issues/4513)) ([fcd01b6](https://github.com/substrate-systems/evermatter/commit/fcd01b6a45c2f46469a6ca17fbdf2b2e7b700f18))
* **hooks:** keep longer saving instructions available to assistants ([#4486](https://github.com/substrate-systems/evermatter/issues/4486)) ([decbcb9](https://github.com/substrate-systems/evermatter/commit/decbcb95b42aa6ce87154252e8380934ac4e4153))
* keep saves and due lists quick and safe while the service starts ([#4511](https://github.com/substrate-systems/evermatter/issues/4511)) ([07bfcfa](https://github.com/substrate-systems/evermatter/commit/07bfcfaf633bb1ac176056912bfa0730629f7d9b))
* **read:** open a page by its short id without the title index ([#4490](https://github.com/substrate-systems/evermatter/issues/4490)) ([b172298](https://github.com/substrate-systems/evermatter/commit/b172298ba1cefe9ae4e31109fc91b410ae8be5fa))
* **recall:** count a word and its ending as one word of a title ([#4516](https://github.com/substrate-systems/evermatter/issues/4516)) ([57adcd4](https://github.com/substrate-systems/evermatter/commit/57adcd467548cded895f5f48d814fe0a532fca1d))
* **recall:** keep release decisions while a background page pass runs ([#4500](https://github.com/substrate-systems/evermatter/issues/4500)) ([620e140](https://github.com/substrate-systems/evermatter/commit/620e140f7f7d30df128f535ba4bc09caefe437d8))
* **recall:** stop repeating three filesystem checks in a warm request ([#4497](https://github.com/substrate-systems/evermatter/issues/4497)) ([0735ea5](https://github.com/substrate-systems/evermatter/commit/0735ea5c3a85b886c11b533601169bb8690c1f17))
* **records:** link a new collection to a parent with several key fields ([#4535](https://github.com/substrate-systems/evermatter/issues/4535)) ([021fce9](https://github.com/substrate-systems/evermatter/commit/021fce9494b5572b186c3099732de4c28e953c3a))
* **saves:** keep saves moving while the page index is behind ([#4489](https://github.com/substrate-systems/evermatter/issues/4489)) ([782115d](https://github.com/substrate-systems/evermatter/commit/782115def9be0aa8718acbc874964f2078e0c324))
* **saves:** let a new user's ordinary first saves land in one call ([#4480](https://github.com/substrate-systems/evermatter/issues/4480)) ([76e0644](https://github.com/substrate-systems/evermatter/commit/76e064411d4b1d3e6b98e2dceed745e94b38d8b9))
* **search:** a list by category never counts a navigation page ([#4488](https://github.com/substrate-systems/evermatter/issues/4488)) ([fa50d87](https://github.com/substrate-systems/evermatter/commit/fa50d87be56fc07e7d97c12c21b7a7a671e7220a))
* **server:** answer only this machine when sign-in is off ([#4484](https://github.com/substrate-systems/evermatter/issues/4484)) ([1ae00bf](https://github.com/substrate-systems/evermatter/commit/1ae00bffabf9b6e8c29c56114eea4396b9abbe20))
* **sources:** read saved links, archives and media files in one defined way ([#4482](https://github.com/substrate-systems/evermatter/issues/4482)) ([7481ef3](https://github.com/substrate-systems/evermatter/commit/7481ef3520c5821ce74e1692af515c2298556174))
* **store:** start a vault restored from a copy taken during a publication ([#4540](https://github.com/substrate-systems/evermatter/issues/4540)) ([f70bcfa](https://github.com/substrate-systems/evermatter/commit/f70bcfa7e800c9a02b78e65b0c16a0ca4080a199))
* **upgrade:** flush the launcher copy to disk once, not once per file ([#4499](https://github.com/substrate-systems/evermatter/issues/4499)) ([383f639](https://github.com/substrate-systems/evermatter/commit/383f6392da31a0133da548001db7b139032b47fa))
* **windows:** setup and saving work, and an installed journey proves it ([#4481](https://github.com/substrate-systems/evermatter/issues/4481)) ([d70816a](https://github.com/substrate-systems/evermatter/commit/d70816a4838419432c83c05c0c0b2af7de8a1ba8))

Acceptance unavailable: it is turned off.


## [0.262.0](https://github.com/substrate-systems/evermatter/compare/v0.261.1...v0.262.0) (2026-12-26)


### What's new

- **The newest pages show during a save**

  Asking for your newest or filtered pages now gets an answer while another page is being saved\, instead of a message that the search is still warming up\.

- **Searches within one kind find more**

  When you search only your goals\, decisions or another kind of statement\, matches with other wording now show up\, also right after you saved something new\.

- **iPhone photos are shown and read**

  Once your server runs this version\, photos in the iPhone\'s HEIC format are shown and read\, and any that were waiting are read without any action from you\.

- **YouTube saves read captions and comments**

  Saving a YouTube link on your own Evermatter server now keeps the video\'s timed captions as text you can search\, and its comments follow a little later\, instead of only the link\.

- **Fewer files wait for your review**

  Evermatter now recognises nearly all the files it wrote itself\, so far fewer of them end up in the list of files waiting for your decision\.

- **Saves answer sooner on large memories**

  On a large memory\, your assistant\'s saves answer sooner\, because they no longer wait each time for an optional topic suggestion that cannot finish\.

- **Searches stay quick as your notes grow**

  Searches no longer slow down as your notes are saved and updated again and again\.

- **Find imported files during a large import**

  During a large import\, you can find a text file by its words soon after it is filed\, while the rest is still being worked through\. Search says when some saved pages may be missing\.

- **Antigravity now reminds itself to save**

  In Google Antigravity\, your assistant now knows how much you want remembered\, and gets a reminder to save after it finishes a piece of work or a helper leaves a file behind\.

- **A plugin for Grok Build**

  Evermatter now has a plugin for Grok Build\, so the assistant there can recall what you saved and keep what matters from your work\.

- **Your skills are named when a session starts**

  With Evermatter\'s session hooks in Claude Code and Codex\, a new session names the skills you keep in Evermatter\, as many as fit\, even without their descriptions\; install the hooks again to get it\.

- **Scripts get the whole answer again**

  When a script runs Claude Code from the command line\, it now gets the answer it asked for\, not a short closing line about saving in its place\.

- **Helpers can open a skill\'s files**

  An assistant using one of your skills can now open the files that come with it\, also when the app it runs in has no way of its own to fetch them\.

- **New sessions start with all your goals**

  With Evermatter\'s session hooks in Claude Code and Codex\, a new session starts with your saved goals and rules for the product at hand\, and says if some are missing\; install the hooks again to get it\.


### Features

* **hooks:** start sessions with the whole profile and remind Antigravity to save ([#4465](https://github.com/substrate-systems/evermatter/issues/4465)) ([365592b](https://github.com/substrate-systems/evermatter/commit/365592b49b35f08cf3c4c31bc8f59c8379059f88))
* **links:** read a YouTube video's captions and comments from its link ([#4267](https://github.com/substrate-systems/evermatter/issues/4267)) ([e66ea22](https://github.com/substrate-systems/evermatter/commit/e66ea22b4319774566461ca008553a864a61c35c))


### Bug Fixes

* **cloud:** open iPhone photos only with a current decoder ([#4467](https://github.com/substrate-systems/evermatter/issues/4467)) ([9df18be](https://github.com/substrate-systems/evermatter/commit/9df18be99cda1f5f71a7cc0b12a44dd64a8a17b9))
* **media:** read iPhone photos on every server, with a current decoder ([#4475](https://github.com/substrate-systems/evermatter/issues/4475)) ([f13c757](https://github.com/substrate-systems/evermatter/commit/f13c7575ec2b1f42cfa059c67849e6f5a3f6502c))
* **search:** answer a search for the newest pages while a page is being saved ([#4479](https://github.com/substrate-systems/evermatter/issues/4479)) ([daab6ba](https://github.com/substrate-systems/evermatter/commit/daab6ba14d6b9e0787d7c8c7d4c0824e5370f47b))
* **search:** find imported files by their words during a large import ([#4462](https://github.com/substrate-systems/evermatter/issues/4462)) ([c140fd1](https://github.com/substrate-systems/evermatter/commit/c140fd161123ebf60ea792370dbd82b1099ff400))
* **search:** keep the search by meaning when one statement has no vector ([#4461](https://github.com/substrate-systems/evermatter/issues/4461)) ([98be4d0](https://github.com/substrate-systems/evermatter/commit/98be4d0f49b1821b1a2fdeb2de5ad410ecd5883d))
* **store:** keep searches quick in a store that has seen many saves ([#4452](https://github.com/substrate-systems/evermatter/issues/4452)) ([4cb7407](https://github.com/substrate-systems/evermatter/commit/4cb74078bff31fe1191a4e2d11bc13bee7714f56))
* **store:** let the store decide instead of the disk, and end two needless waits after a save ([#4469](https://github.com/substrate-systems/evermatter/issues/4469)) ([bb567a7](https://github.com/substrate-systems/evermatter/commit/bb567a7a7315da741074caa78d4d1d3e04053894))


### Performance

* **server:** keep garbage collection from holding the server ([#4477](https://github.com/substrate-systems/evermatter/issues/4477)) ([38f2d4d](https://github.com/substrate-systems/evermatter/commit/38f2d4d5a7b7333ba1470ada97c0c32191f0f399))

Acceptance unavailable: it is turned off.


## [0.261.1](https://github.com/substrate-systems/evermatter/compare/v0.261.0...v0.261.1) (2026-12-25)


### What's new

- **Hidden notes stay unnamed for limited agents**

  Limited agents no longer see names of notes they cannot open in links\. PDFs\, pictures and other files that are not text are not checked inside\, and many searches can still reveal a name\.

- **The agenda works from any folder**

  A script that asks for your agenda now gets it from any folder on your computer\, instead of being refused because of an unrelated settings file there\.

- **Your settings no longer depend on the folder**

  If an app stops finding your notes after this update\, ask your assistant to name your notes folder for that app\, or run setup again and let it replace that app\'s entry\.

- **Ending all sessions tells you where it worked**

  The command that ends every session now says where it ended them\, and tells you when it ended none\.


### Bug Fixes

* **cloud:** offer a new place only where memory and CPU allow it ([#4464](https://github.com/substrate-systems/evermatter/issues/4464)) ([732a1f2](https://github.com/substrate-systems/evermatter/commit/732a1f2d9aaa068df7105f5c31fbf0fc7083d95d))
* **cloud:** tighten the cluster reader checks and record its live evidence ([#4460](https://github.com/substrate-systems/evermatter/issues/4460)) ([876d424](https://github.com/substrate-systems/evermatter/commit/876d4240625d8fbd1f5ec6f2e2ed1e04dc5d31dc))
* **config:** take folder settings and models only from where the operator put them ([#4456](https://github.com/substrate-systems/evermatter/issues/4456)) ([6e3911d](https://github.com/substrate-systems/evermatter/commit/6e3911d2840d60205aa996ea2d5421f4a08eca0d))
* **governance:** name no withheld page in a restricted caller's page and search answers ([#4373](https://github.com/substrate-systems/evermatter/issues/4373)) ([3d54c2c](https://github.com/substrate-systems/evermatter/commit/3d54c2ce94e14561524fc3a1f2d59287ef148468))

Acceptance unavailable: it is turned off.


## [0.261.0](https://github.com/substrate-systems/evermatter/compare/v0.260.0...v0.261.0) (2026-12-25)


### What's new

- **Large plans are no longer missing**

  A plan with more than about eighty open items was missing when your assistant looked at your memory before an answer\. Now it sees up to 200 of them\.

- **A save no longer hides unchanged pages**

  Right after a save\, a recall could miss people\, projects and pages that had not changed\. It now knows them\.

- **Lists with many saved views can be made**

  Asking your assistant for a new list with fourteen or more saved views now makes the list\, instead of stopping with an error\.

- **A replaced picture leaves its notes**

  When you replace a picture\, the old one no longer shows up beside the notes that link to it\.

- **Search says when a page was not ready**

  When a page is not ready yet for search by meaning\, your assistant now learns that the results may miss it\, instead of getting a list that looks complete\.

- **An edit sent twice is saved once**

  When your assistant sends the same edit again because Evermatter was busy\, the edit is now saved once instead of twice\.

- **Excluded pages stay out of histories**

  When you ask how a conclusion changed over time\, a page that you have excluded no longer shows up as one of its earlier or later versions\.

- **Finished plan items no longer show as open**

  When you finish\, rename or drop an item of a plan\, your assistant\'s next look at your memory shows it as it is now\, and no longer with its old name or state\.

- **A refused save keeps your text more reliably**

  When a save is refused while your computer is busy\, Evermatter now tries longer to keep its text\. An empty folder no longer blocks new notes on a subject\.

- **Folders you protected stay protected**

  A page in a folder that you closed or made read\-only can no longer be edited\, moved or deleted\, and a closed page answers as if it does not exist\.

- **Slow pictures now have a time limit**

  A picture that takes too long to read no longer keeps other pictures waiting without end\. If only part of its text could be read\, its page and your search results say so\.

- **Forgetting reaches chat recaps**

  When you ask your assistant to forget something\, it can now also take it out of the recap of an earlier chat\. The old text no longer comes up\, and your assistant tells you that it stays stored\.

- **Protected uploads confirm the save**

  Sending a protected file straight to your memory now confirms that it was saved\, instead of showing a server error after saving it\.

- **Wrong project names are caught before sending**

  When you save a file under a project whose name Evermatter cannot use\, it now tells you the right spelling before the file is sent\.

- **Pages from private sources stay private**

  A page that names a private page as its source is now private as soon as you save it\, and it stays private when you move it or put it in the trash\.

- **Statements stay findable after an update**

  After an update\, search by meaning finds the statements in your older pages again\, without you having to save those pages first\.


### Features

* **media:** limit the reading of one picture and keep what was read ([#4449](https://github.com/substrate-systems/evermatter/issues/4449)) ([335d2b8](https://github.com/substrate-systems/evermatter/commit/335d2b817b809968caa222461de77630218ebd95))
* **read:** let the read engine answer searches and recalls ([#4453](https://github.com/substrate-systems/evermatter/issues/4453)) ([a0b1e89](https://github.com/substrate-systems/evermatter/commit/a0b1e8925b52859b775e3720d46efd2d8fd1c7ba))
* **recall:** find words inside records and pictures, switched off ([#4450](https://github.com/substrate-systems/evermatter/issues/4450)) ([c47d96e](https://github.com/substrate-systems/evermatter/commit/c47d96e2c17b0c2695a906d14211b57ac940dad9))


### Bug Fixes

* **access:** keep protected folders shut in every call that names a path ([#4440](https://github.com/substrate-systems/evermatter/issues/4440)) ([be343bf](https://github.com/substrate-systems/evermatter/commit/be343bfd493ab313a27834a285196596b72c72e4))
* **ci:** wait out a rate limit when a shard installs an earlier release ([#4441](https://github.com/substrate-systems/evermatter/issues/4441)) ([dbd8337](https://github.com/substrate-systems/evermatter/commit/dbd83370101cdfaac0878f2cf33f6b519ad84b0b))
* **governance:** refuse a restricted writer's change to the access file ([#4442](https://github.com/substrate-systems/evermatter/issues/4442)) ([63bf3c3](https://github.com/substrate-systems/evermatter/commit/63bf3c399b7de723c3cfcb580d80b8a12acab3a5))
* **save:** keep the text of a refused save, and let no empty folder refuse one ([#4451](https://github.com/substrate-systems/evermatter/issues/4451)) ([ef0b6e1](https://github.com/substrate-systems/evermatter/commit/ef0b6e1fd41f0e1af11f13b332ac44ca9caeeea2))
* **search:** renew statement vectors by themselves after a parser update ([#4445](https://github.com/substrate-systems/evermatter/issues/4445)) ([24f36aa](https://github.com/substrate-systems/evermatter/commit/24f36aaf72c4f0f7e0f6c40e2f6593dba8ed83c1))
* **sources:** say how to leave a part out when a source cannot be deleted ([#4447](https://github.com/substrate-systems/evermatter/issues/4447)) ([570af35](https://github.com/substrate-systems/evermatter/commit/570af356a4beecc5378e11ba25022e49935313be))
* **store:** keep pages that cite a private page private before indexing and in the trash ([#4420](https://github.com/substrate-systems/evermatter/issues/4420)) ([06a80c2](https://github.com/substrate-systems/evermatter/commit/06a80c2ae275a344ff6261db6ece2d5ce73abf41))
* **upload:** answer a protected upload with its receipt, not a server error ([#4448](https://github.com/substrate-systems/evermatter/issues/4448)) ([e706e5c](https://github.com/substrate-systems/evermatter/commit/e706e5c1f1ee9f0e769e17ac4dd130ac1d58acbf))

Acceptance unavailable: it is turned off.


## [0.260.0](https://github.com/substrate-systems/evermatter/compare/v0.259.2...v0.260.0) (2026-12-24)


### What's new

- **A replaced point is listed once**

  When a newer point in a note replaces an older one\, your assistant now sees that replacement once instead of twice\.

- **The health check shows late memory**

  The health check now shows how often a new chat or a message did not get its context from memory in time\.

- **One recap per conversation**

  Saving a recap twice in quick succession now updates the first page\. Before\, the earlier text could stay beside the new one\.


### Features

* **read:** read more pages in the engine, and use Python when it is wrong ([#4437](https://github.com/substrate-systems/evermatter/issues/4437)) ([a352700](https://github.com/substrate-systems/evermatter/commit/a352700aeb462ee45bd6c51e80a0fe68d6cd0519))

Acceptance unavailable: it is turned off.


## [0.259.2](https://github.com/substrate-systems/evermatter/compare/v0.259.1...v0.259.2) (2026-12-24)


### What's new

- **Memory answers beside failed saves**

  Your assistant can now answer from your memory also when several earlier saves still need attention\.

- **Private folders stay private after a slip**

  If the file that keeps folders private has a mistake\, the rules from before it now stay in force and your assistant tells you\. Folder names also work with the main folder in front\.

- **A refused save clears once it goes through**

  When a refused change to a page or a plan item goes through on a later try\, it no longer shows as unsaved\. When in doubt\, it stays on the list\.

- **A file that was not saved stays listed**

  When a file could not be saved\, saving another file with the same title no longer takes it off the list of unsaved items\; saving that same file does\.

- **Correcting a source no longer blocks other saves**

  Finding the source that a correction names now happens before Evermatter starts to save\, so other saves do not have to wait for it\.

- **Retracted records stop showing as due**

  When you retract a record\, anything that was due only because of it leaves your due list right away\, instead of staying there for a while\.

- **Saved items no longer listed as failed**

  When a refused text save works on a second try\, its earlier failure now usually clears by itself even on a slow disk\, so the kept copy is not saved a second time\.

- **A page you just saved is found next time**

  What you saved a moment ago is now ready for the next question\, where Evermatter could sometimes answer without it before\.

- **A slow search still answers**

  When comparing your saved statements by meaning takes too long\, a search now stops there\: your assistant gets the word matches\, or is told to try again\, instead of waiting with no answer\.

- **Edits right after an update do not hang**

  An edit that you make while Evermatter is still starting up after an update is now taken at once and applied when it is ready\, instead of making you wait until it times out\.

- **Your answer about a long page is kept**

  When a save asks whether a long page should stay in one piece\, your answer is now recorded\, also in a new memory\, and the question does not come back\.

- **Cite a kept Markdown file by its name**

  You can now cite a Markdown file that you keep as evidence by its path or by the title that Evermatter shows\; before\, such a save was refused\.

- **Finishing an inbox to\-do takes one step**

  When a to\-do in the inbox cannot be marked done yet\, Evermatter now names everything it still needs in one answer instead of one thing at a time\.

- **Repair only the wrong part of a refused edit**

  A refused change to a page or a to\-do can now be finished by correcting only the part that was wrong\, without sending the whole change again\.

- **Saves name the words they left out**

  When a file or text is already saved\, saving it again now tells you which of your words\, such as a caption or a transcript\, were not added\, and an unsaved item stays listed until nothing is missing\.


### Bug Fixes

* **access:** read the access file as its author wrote it, and say when it cannot be read ([#4435](https://github.com/substrate-systems/evermatter/issues/4435)) ([1d0483b](https://github.com/substrate-systems/evermatter/commit/1d0483be8e7e74cf3e8a3a35a381856f30943584))
* **saves:** let a recall answer beside unsettled saves ([#4436](https://github.com/substrate-systems/evermatter/issues/4436)) ([50c51ce](https://github.com/substrate-systems/evermatter/commit/50c51ce6b0dc360f3f837d09cfd4cd90a92d819d))
* **saves:** repair refused saves in one step and list only saves that are really missing ([#4434](https://github.com/substrate-systems/evermatter/issues/4434)) ([c468ee8](https://github.com/substrate-systems/evermatter/commit/c468ee8ca4c5c708f3f295b7763f93a4c3f58e95))

Acceptance unavailable: it is turned off.


## [0.259.1](https://github.com/substrate-systems/evermatter/compare/v0.259.0...v0.259.1) (2026-12-24)


### What's new

- **Saving a file no longer waits its turn**

  When you ask your assistant to save a file from your computer while Evermatter is busy\, the upload now starts at once instead of being refused\.

- **A clear way to keep every file**

  With the Evermatter plugin from Claude\'s directory\, your assistant now tells you when it cannot keep a file and gives you the link to your Home page\, where you can add the file yourself\.

- **Quicker checks in Claude Code**

  If you run Evermatter on your own computer\, the small checks beside your chat in Claude Code now start faster\.

- **A reminder to keep reports from helpers**

  When your assistant lets helpers do research in Claude Code\, it is now reminded to keep the reports they wrote\, and to tell you which ones it could not keep\.

- **Two assistants can upload side by side**

  Two assistants on one computer can now both save files to Evermatter\, even when one of them runs an older version\. Before\, one could stop the other\'s next upload\.

- **A waiting save no longer disappears**

  When a waiting save needs an answer about its subject area\, Evermatter now says that it was not saved and keeps its text\.

- **Large memories need less working memory**

  A memory with tens of thousands of notes now needs much less of the computer\'s memory while it starts and while it reviews itself\.

- **A save sent twice is kept once**

  When your assistant sent the same save again while other saves were waiting\, the text could end up on the page twice\. Now it is there once\.

- **Links on short notes no longer look lost**

  When your assistant saves a short note with a link\, the link now shows when that note is read back\, and a cited source lists the note\, so the link no longer looks lost\.

- **Titles of excluded pages are not looked up**

  A link to a page that you have excluded now stays as it was saved\: your assistant no longer looks up the page\'s title for it\. The saved link still shows the page\'s file name\.

- **Your assistant can fetch files again**

  On Evermatter Cloud\, an assistant that can run programs on your computer can again fetch saved originals itself\. You sign in once for all the files it fetches together\.

- **Pages full of links no longer stall**

  A page with very many links or unfinished brackets is now read quickly\, instead of holding up search and everything else while it is read\.

- **A deleted page is gone at once**

  After you delete\, move or rewrite a page\, the very next answer from memory no longer brings back its old text\. Before\, it could still show up for a short while\.

- **Crops stay linked to their original**

  A part of a picture that your assistant saves now keeps its link to the full picture\, even when the computer is busy\.


### Bug Fixes

* **bench:** share one compiled-Python folder across disposable servers ([#4429](https://github.com/substrate-systems/evermatter/issues/4429)) ([6b5e8f1](https://github.com/substrate-systems/evermatter/commit/6b5e8f196b96d4504a07799a08bc4306509bbdc1))
* **capture:** keep files that helpers write, and make uploads and hooks reliable ([#4431](https://github.com/substrate-systems/evermatter/issues/4431)) ([e489441](https://github.com/substrate-systems/evermatter/commit/e489441d658cb26fa80481096bf8ebba62de1cab))
* **cloud:** finish an upgrade whose catalogue rebuild is long, and let assistants download originals ([#4416](https://github.com/substrate-systems/evermatter/issues/4416)) ([e79aad0](https://github.com/substrate-systems/evermatter/commit/e79aad026e7ef4ef1506f3ce959d929d52a53b81))
* **memory:** hold one copy of each page through start, search statistics and audit ([#4427](https://github.com/substrate-systems/evermatter/issues/4427)) ([eeb1b06](https://github.com/substrate-systems/evermatter/commit/eeb1b06dc2e6cb8994025bb53dec9be8df485717))
* **reads:** keep the title of an excluded page out of a shown link ([#4426](https://github.com/substrate-systems/evermatter/issues/4426)) ([15ef57d](https://github.com/substrate-systems/evermatter/commit/15ef57d2800557925b3c978a005f7dddcb73816d))
* **recall:** leave a deleted or changed page out of the very next recall ([#4425](https://github.com/substrate-systems/evermatter/issues/4425)) ([5e59fef](https://github.com/substrate-systems/evermatter/commit/5e59fef28a373e06b3f38fec0e0f2d12a1299fed))
* **saves:** make a cut-short store again, and keep a crop's link to its original ([#4421](https://github.com/substrate-systems/evermatter/issues/4421)) ([5c6ac1e](https://github.com/substrate-systems/evermatter/commit/5c6ac1e05f381f5890571fa0d473ef44a77f1339))
* **saves:** store a save once when the client sends it again behind a queue ([#4424](https://github.com/substrate-systems/evermatter/issues/4424)) ([b4574a0](https://github.com/substrate-systems/evermatter/commit/b4574a0f5ac490ff1ade3271829f446e97bc9f17))
* show a one-line observation's links in a store vault ([#4430](https://github.com/substrate-systems/evermatter/issues/4430)) ([8cb853d](https://github.com/substrate-systems/evermatter/commit/8cb853d138d781656544de85df25787b108c29d8))

Acceptance unavailable: it is turned off.


## [0.259.0](https://github.com/substrate-systems/evermatter/compare/v0.258.0...v0.259.0) (2026-12-23)


### What's new

- **Voice names stay right on recordings**

  Naming or swapping voices now keeps the page and each name intact\, and a transcript you add no longer replaces an older one that shows who spoke unless you ask\.

- **Name voices on older recordings**

  Asking your assistant to name who spoke on an older recording now works\, instead of being refused because the recording\'s page lists no voices\.

- **Full speed sooner after an update or restart**

  After an update or a restart\, Evermatter now gets back to full speed sooner\, also when you keep long logs that grow every day\.

- **New collections no longer hold up saves**

  You can make a new collection while Evermatter checks your vault in the background\, and the saves you send after it no longer have to wait\.

- **Saving no longer waits for a suggestion**

  Saving a page is no longer held up by the check behind an optional suggestion about its topic\; when that check takes too long\, you get no suggestion\.

- **Short answers from memory stay short**

  When your assistant asks your memory for a short answer\, it now gets one\: what fits your question comes first\, your own skills follow while there is room\, and the reply says what was left out\.

- **Background work leaves your computer room**

  When your computer is busy\, Evermatter now prepares newly saved pages for search more slowly\, which leaves more room for your other programs\, and every page still gets its turn\.

- **Connections survive a folder move**

  Rearranging the folders of a vault now keeps which pages support others and which pages are marked sensitive through them\, where before both could be lost\.

- **Updates keep the storage engine current**

  Updating the Evermatter service now also replaces an outdated storage engine under your memory\, and the health check says which version the service runs\.

- **Slow parts stay visible until fixed**

  When something that should take under a second turns slow\, your assistant is now told which part it is\, and keeps being told until it is fast again\.

- **Smaller installs keep a search log too**

  If you use Evermatter without search by meaning\, your computer now logs what you look up and open\, so a review of old pages knows which ones you still use\. One setting turns the log off\.

- **Pages that cite a private page stay private**

  A page that cites a private page by part of its folder path is now private too\. After the update\, apps with limited access are asked to try again until every page is checked\.


### Features

* **reads:** add a Rust engine for page reads and records, off by default ([#4410](https://github.com/substrate-systems/evermatter/issues/4410)) ([408dcfe](https://github.com/substrate-systems/evermatter/commit/408dcfedb0f51134635ccc80ad83c908ccb2619b))
* **recall:** fit the default connector reply to the size asked for ([#4414](https://github.com/substrate-systems/evermatter/issues/4414)) ([0c3aa31](https://github.com/substrate-systems/evermatter/commit/0c3aa318721277f6f4f0991a53010f64cb2f2b9d))


### Bug Fixes

* **media:** name the voices on older recordings and keep the names ([#4413](https://github.com/substrate-systems/evermatter/issues/4413)) ([0213caf](https://github.com/substrate-systems/evermatter/commit/0213caf347a4649dec4d316eeefba3d223a38e50))
* **store:** finish the page pass after an update sooner ([#4418](https://github.com/substrate-systems/evermatter/issues/4418)) ([15863c3](https://github.com/substrate-systems/evermatter/commit/15863c3beca1d25f3014e9763c401444ffeef5bc))
* **store:** keep a page private when it cites a private page by part of its path ([#4406](https://github.com/substrate-systems/evermatter/issues/4406)) ([b57e2ea](https://github.com/substrate-systems/evermatter/commit/b57e2ea9b4db644b07bb1247cc0a4b4720f6b4b0))
* **store:** keep connections and sensitivity when a vault's folders move ([#4403](https://github.com/substrate-systems/evermatter/issues/4403)) ([6af1748](https://github.com/substrate-systems/evermatter/commit/6af174891d71430635a5c447eec1252b1c2aa0e7))
* **store:** let a new collection and page saves through while background checks run ([#4417](https://github.com/substrate-systems/evermatter/issues/4417)) ([82e1dab](https://github.com/substrate-systems/evermatter/commit/82e1dab06ca64585b698d62cb691a17bb15ac0fe))


### Performance

* **search:** let the text vector job leave room for other programs ([#4415](https://github.com/substrate-systems/evermatter/issues/4415)) ([d169389](https://github.com/substrate-systems/evermatter/commit/d169389f9c170d8d7e73e0f460861bd0f5686f2e))

Acceptance unavailable: it is turned off.


## [0.258.0](https://github.com/substrate-systems/evermatter/compare/v0.257.0...v0.258.0) (2026-12-23)


### What's new

- **Saves work after a big rename**

  After you rename a page that many others link to\, new saves go through straight away instead of being turned away until all your notes are read again\.

- **Notes connect to the sources they cite**

  When a note lists the sources it came from or the note it replaces by a short name\, Evermatter now connects it to those pages\, including for notes you saved before\.

- **Updates finish on a busy computer**

  An update that takes hold slowly on a busy computer is no longer reported as failed\, and its last steps now run too\.

- **Old failed saves stay out of other answers**

  Your assistant no longer brings up an old failed save in an unrelated answer\. It tells you after it saves something for you\, or when you ask\.

- **What you asked to forget stays out of answers**

  When you ask your assistant to forget part of a saved conversation\, searches and recall use the corrected version and no longer quote the old one\.

- **A plugin for Antigravity**

  Evermatter now has a plugin for Antigravity\. It connects the assistant to your memory and\, at the highest involvement level\, reminds it to save what lasts\.

- **Upgrading a memory no longer stops**

  Upgrading an older memory to the faster way of keeping it now works when a sensitive page also carries its list of connections\, where before the upgrade refused\.

- **Deleting and restoring private pages is faster**

  Deleting a restricted page\, or bringing it back from the trash\, is now much quicker\, even when you have a long history\.

- **New collections answer to their title**

  Naming a collection by its title just after it was made now says it is still being set up and to try again\, instead of saying that no such title is available\.

- **Restored memories are searchable sooner**

  After you restore or import your memories\, search by meaning covers all of them sooner\, because each page is now prepared once instead of twice\.

- **Searching right after a restore works**

  A search made right after setting up\, or after restoring a backup\, is now answered instead of being refused and leaving later searches slower until a restart\.


### Features

* **plugins:** bring recall and saving to the Codex, Antigravity and Grok Build plugins ([#4392](https://github.com/substrate-systems/evermatter/issues/4392)) ([ee5b1b1](https://github.com/substrate-systems/evermatter/commit/ee5b1b1999c492a82d4f5006fbfe68ceb1b7535e))


### Bug Fixes

* **graph:** follow a short frontmatter link to the page it names ([#4407](https://github.com/substrate-systems/evermatter/issues/4407)) ([02318ad](https://github.com/substrate-systems/evermatter/commit/02318ad2d836f1bd9f745409f4c141e72f4b1f8a))
* **saves:** keep old failed saves out of other answers and say which save failed ([#4409](https://github.com/substrate-systems/evermatter/issues/4409)) ([1c65dcd](https://github.com/substrate-systems/evermatter/commit/1c65dcd27b5fff2cdd8695df0ecb00fd0a5d7246))
* **sources:** let no reply name or quote a replaced Source ([#4401](https://github.com/substrate-systems/evermatter/issues/4401)) ([1b49c24](https://github.com/substrate-systems/evermatter/commit/1b49c24c5ab335b631f92a4b0c123c7c0d8c032f))
* **store:** clear the faults that block the store-mode acceptance run ([#4400](https://github.com/substrate-systems/evermatter/issues/4400)) ([3984fa8](https://github.com/substrate-systems/evermatter/commit/3984fa8f915db480b8dabd9839b1411ad2426fd1))
* **store:** keep page saves landing after a change to many pages ([#4408](https://github.com/substrate-systems/evermatter/issues/4408)) ([06a5ce2](https://github.com/substrate-systems/evermatter/commit/06a5ce2871d95d6515ee22a22ade62a0120df31d))
* **store:** migrate a sensitive page that still carries its relationships block ([#4402](https://github.com/substrate-systems/evermatter/issues/4402)) ([f609d08](https://github.com/substrate-systems/evermatter/commit/f609d08cb1373c4499cd5e196216eccc478bb84c))

Acceptance unavailable: it is turned off.


## [0.257.0](https://github.com/substrate-systems/evermatter/compare/v0.256.0...v0.257.0) (2026-12-22)


### What's new

- **Collection lists answer in time**

  Listing your collections now answers in time\, and names the collections it had no time to check\, instead of running long and failing\.

- **Record edits survive unrelated changes**

  An edit to a record that changed meanwhile in other fields now goes through\, instead of being refused and asking for the record again\.

- **Record values with units now save**

  A record value you give with a unit\, such as 5 g\, now saves when the save also adds a field or Evermatter is busy\, instead of being refused as the wrong type\.

- **Refused record saves no longer look saved**

  A record save that also adds a new field and is refused now says so and keeps what you sent\, instead of reporting it as saved\.

- **Refused saves say what to change**

  When the content of a note is refused\, the message now lists the fix for each problem found in it\, and a change to a note that is still waiting to be saved is refused at once instead of failing later\.

- **More saves go through as sent**

  Saves now go through when your assistant names a page by its id\, sends one recap point as plain text\, or gives a research note its one project in a list\.

- **Saves that collide now finish**

  A save that ran into another save changing a shared file at the same moment now tries again by itself and finishes\, instead of failing and waiting for you\.

- **Update older plugins to keep uploading**

  Older plugins stop uploading files until you update them\. On Evermatter Cloud\, your assistant no longer downloads a stored original\; you open it from a link\.

- **Saved photos and decisions say more**

  A saved photo takes its title from the title your assistant gives it\, or else from its caption\, and a saved decision points your assistant to the older decision it may replace\.

- **Old failed saves become a count**

  Your assistant names a failed save for 15 minutes\, then only counts it and says where to find the full list\, so a failure from hours ago no longer fills every reply\.

- **Restoring and moving pages is quicker**

  Bringing a page or a small folder back from the trash\, or moving it\, now takes less time when you have many pages\, because Evermatter no longer reads all of them again\.

- **Recall finds the latest state of your work**

  When you ask about earlier work\, your assistant now gets its latest saved state instead of older drafts\, and a search kept to one project says what it left out\.

- **Assistants check your decisions first**

  Your assistant is now told to check the decisions you recorded before it asks you to choose\. It should still ask you about money\, live systems and anything public\.

- **Quicker answers beside your data tables**

  If your memory holds data tables\, your assistant now recalls what it knows much faster\, above all right after you save something\.

- **Faster records when some are private**

  When you keep some topics private from an app\, that app now gets answers from your records much faster\, and your own saves to those records take less time too\.

- **Saving a note answers sooner**

  When you save a note\, your assistant now gets its answer sooner\, even if you keep many record collections\. It still tells you which collection the note belongs in\.

- **Every request does a little less work**

  Evermatter no longer rewrites its whole activity log each time your assistant asks it something\.

- **Removing a field from records works**

  Your assistant can now remove a field from a record\, and when it tries to drop a field that records still hold\, it is told which records to clear first\.

- **Restoring an older backup works again**

  A backup made before an update can now be restored on a new computer after the update\, where before it could stop with a message that the data still needed updating\.

- **New saves show up in your next recall**

  Something you save now shows up when your assistant next recalls your memory a little later\, instead of only after several more recalls\.

- **Saved notes find their list in every vault**

  Saving a note now suggests the tracked list it belongs in\, with its page on how to fill it in\, in every kind of vault\.

- **More wrong saves refused at once when busy**

  While Evermatter is busy\, adding a plan item or editing a record row with a field the collection does not have\, or saving to a collection that does not exist\, is now refused at once\, with what to fix\.

- **Queued notes show their title**

  When Evermatter queues a new note\, its answer now names the note by its title\. A queued save\'s reference given as a note now says it is not a note\, instead of saying the note is missing\.

- **Waiting saves list reports delays truthfully**

  Listing the waiting saves now says Evermatter is starting only when it really is\, and reports any other delay as it is\, instead of calling it a start\.

- **Refused saves keep what you sent**

  When your assistant\'s save is refused\, Evermatter now keeps what it sent\, even the first time\, and tells it a way to finish the save that actually works\.

- **Measured numbers keep their units**

  Your assistant can now save measurements with their units and link a new list to the one it belongs to\, so totals and percentages work out later\.

- **Saved calculations rerun on your latest numbers**

  Where SQL queries are turned on for your memory\, your assistant can save a calculation with a list\, such as a yield or a percentage\, and rerun it on the numbers stored now\.


### Features

* **capture:** captured files and decisions say what they are; failed saves stay with their conversation ([#4343](https://github.com/substrate-systems/evermatter/issues/4343)) ([286bd54](https://github.com/substrate-systems/evermatter/commit/286bd54218268a947f98dcf70dd538d14bc3af9e))
* **recall:** consult standing decisions at every decision point ([#4376](https://github.com/substrate-systems/evermatter/issues/4376)) ([34a878c](https://github.com/substrate-systems/evermatter/commit/34a878c13c21471dfc1b25cc316d509703ba0217))
* **records:** an update can remove fields, and a refused field removal names the items to clear ([#4371](https://github.com/substrate-systems/evermatter/issues/4371)) ([93ee1da](https://github.com/substrate-systems/evermatter/commit/93ee1dae7d1f73af624b83d681a5b14c6014b6c3))
* **records:** link collections, keep units and save SQL views ([#4357](https://github.com/substrate-systems/evermatter/issues/4357)) ([aff28ef](https://github.com/substrate-systems/evermatter/commit/aff28ef5f356854559fdeacb0bc3c2ed7ba9a2bd))
* **tests:** one command runs the tests a change is likely to break ([#4385](https://github.com/substrate-systems/evermatter/issues/4385)) ([b938afa](https://github.com/substrate-systems/evermatter/commit/b938afa8b140c1bfede4c2cea2475341c62b78f7))
* **upload:** return upload values, not commands, and ship one upload block ([#4378](https://github.com/substrate-systems/evermatter/issues/4378)) ([b2a4c0c](https://github.com/substrate-systems/evermatter/commit/b2a4c0c1407c65e885ca7ccb4e3ef0eb5d0e3a70))


### Bug Fixes

* **activation:** keep the REST door within its budget and attribute recall time ([#4360](https://github.com/substrate-systems/evermatter/issues/4360)) ([55fbd15](https://github.com/substrate-systems/evermatter/commit/55fbd1570de5d50000959698a4e5daa424a2759a))
* **ci:** keep the likely-tests job inside its time ([#4390](https://github.com/substrate-systems/evermatter/issues/4390)) ([faed174](https://github.com/substrate-systems/evermatter/commit/faed17458ce98b1f2e2efb25193bdd834338849e))
* **intake:** refuse the last certain busy failures at the call and name the right input for a non-note reference ([#4377](https://github.com/substrate-systems/evermatter/issues/4377)) ([05a8865](https://github.com/substrate-systems/evermatter/commit/05a8865da4833488490ca3bfea8e604a7da8acd2))
* **ledger:** stop rewriting the whole call ledger on every call ([#4383](https://github.com/substrate-systems/evermatter/issues/4383)) ([4d61dca](https://github.com/substrate-systems/evermatter/commit/4d61dcad00d867aac3f1befe0bd18ccca43c5bef))
* **recall:** a save reaches the next recall, and declared collections route in every vault mode ([#4375](https://github.com/substrate-systems/evermatter/issues/4375)) ([9e1695f](https://github.com/substrate-systems/evermatter/commit/9e1695fd46dfcfb3cc52349f865560c7e7e21718))
* **recall:** lead with a thread's newest revision and say what a project filter left out ([#4386](https://github.com/substrate-systems/evermatter/issues/4386)) ([eb3f232](https://github.com/substrate-systems/evermatter/commit/eb3f2325dd72e93509dbee08c754e4ee2a68900d))
* **saves:** keep a vault's first refused save, land the offered redeem, refuse unbound redeems ([#4359](https://github.com/substrate-systems/evermatter/issues/4359)) ([feacd2c](https://github.com/substrate-systems/evermatter/commit/feacd2ce3b521ca2f46b9e21aaabd264bb70f1bc))
* **saves:** keep the records routing step inside its allowance ([#4384](https://github.com/substrate-systems/evermatter/issues/4384)) ([a8004f6](https://github.com/substrate-systems/evermatter/commit/a8004f644458a98a5c389ec9e8b5e273859053d2))
* **saves:** land refused and colliding saves, and never report an unwritten row as saved ([#4396](https://github.com/substrate-systems/evermatter/issues/4396)) ([b578575](https://github.com/substrate-systems/evermatter/commit/b5785751bcc67a0697985cd9560791f2238928fd))
* **store:** an owner can adopt a restored store that an earlier release wrote ([#4380](https://github.com/substrate-systems/evermatter/issues/4380)) ([3440729](https://github.com/substrate-systems/evermatter/commit/3440729dbc04cf55583a3ea2b2f2f86c739fbe7f))


### Performance

* **records:** decide private rows once per kind and find a table's page without a full read ([#4382](https://github.com/substrate-systems/evermatter/issues/4382)) ([f9f4d0b](https://github.com/substrate-systems/evermatter/commit/f9f4d0b9070ba760844733bda19ac8d8419b9fe7))
* **store:** page reads, moves and recoveries stop repeating whole-vault work ([#4389](https://github.com/substrate-systems/evermatter/issues/4389)) ([9eeac15](https://github.com/substrate-systems/evermatter/commit/9eeac15c612f9b07ef2440af6aa7b2f97443d3b1))

Acceptance unavailable: it is turned off.


## [0.256.0](https://github.com/substrate-systems/evermatter/compare/v0.255.2...v0.256.0) (2026-12-22)


### What's new

- **A folder path as a collection is refused at once**

  A save that names a folder instead of the collection file is now refused at once\, even while Evermatter is busy\, with the file path to use\, instead of failing later\.

- **Wrong plan fields refused even when busy**

  An update to a plan with a field the plan does not have is now refused at once\, with what to fix\, even while Evermatter is busy\, instead of failing later\.

- **Queue listing says when Evermatter is starting**

  While Evermatter restarts\, listing the waiting saves now says it is starting and to try again shortly\, instead of ending in an error trace\.

- **A stuck graph now rebuilds itself**

  When Evermatter restarts and the connections between your notes are missing\, it now rebuilds them by itself\, and the health check no longer reports all is well while they stay stuck\.

- **Listening history refreshes on its own**

  Your connected listening history can now refresh itself on a schedule\, saves only new or changed plays\, and tells you how complete it is and how to fill older gaps\.

- **Tracked lists suggest less and date their rows**

  Saved pages suggest a tracked list only when they match its rule\, and more answers say when a list row last changed\.

- **Checkpoint hooks keep your session context**

  With the optional memory checkpoint hooks turned on\, your assistant now keeps its usual session context\, sees less repeated text\, and can open a checkpoint without guessing\.


### Features

* **cloud:** one approval per platform upgrade, with a card, a plan and an attended run ([#4361](https://github.com/substrate-systems/evermatter/issues/4361)) ([753a2f8](https://github.com/substrate-systems/evermatter/commit/753a2f837263c51ebdaa2a958f9437e9b1513318))
* **connected-sources:** refresh listening history on a schedule ([#4325](https://github.com/substrate-systems/evermatter/issues/4325)) ([0afcd21](https://github.com/substrate-systems/evermatter/commit/0afcd21a4d699a527f82bec686a176c4534827f6))


### Bug Fixes

* **cloud:** stop treating a dev-only cellctl lock change as a platform input ([#4366](https://github.com/substrate-systems/evermatter/issues/4366)) ([57fa61e](https://github.com/substrate-systems/evermatter/commit/57fa61e3f15a56d70b84034791a20269a240e95e))
* **graph:** rebuild a graph whose sidecar is missing, and alarm on a stuck sync ([#4370](https://github.com/substrate-systems/evermatter/issues/4370)) ([a615bf8](https://github.com/substrate-systems/evermatter/commit/a615bf83ed6e8a6d5ab926cb65b0787f5b1f02ec))
* **hooks:** checkpoint hooks keep session context and offer a ready declaration ([#4353](https://github.com/substrate-systems/evermatter/issues/4353)) ([32cc5e9](https://github.com/substrate-systems/evermatter/commit/32cc5e97b99acd490d19699dbf67ed1075a7ced8))
* **hooks:** offer restore checkpoints only where they bound reads, and close task 6.26 ([#4368](https://github.com/substrate-systems/evermatter/issues/4368)) ([6bade38](https://github.com/substrate-systems/evermatter/commit/6bade38f9ad981d9ca9eda37093a5cbef81b2d16))
* **import:** a stopped job's status shows no activity, even before its timings are dropped ([#4367](https://github.com/substrate-systems/evermatter/issues/4367)) ([1067e31](https://github.com/substrate-systems/evermatter/commit/1067e31981f480a819a86de387ac9293b48b33fc))
* **intake:** refuse at the call what the replay refuses, with the direct call's next step ([#4349](https://github.com/substrate-systems/evermatter/issues/4349)) ([8b6ff69](https://github.com/substrate-systems/evermatter/commit/8b6ff6913d80dd26e1b5d577c3a3fb34d71d4687))
* **records:** suggest a collection only by its declaration, and show a row's age and id in more replies ([#4358](https://github.com/substrate-systems/evermatter/issues/4358)) ([cd56b80](https://github.com/substrate-systems/evermatter/commit/cd56b8005d427a0922000a1f7be70951eda0368c))


### Performance

* **working-set:** background warm-ups and matrix catch-ups do less, and slow-call samples name short-lived threads ([#4365](https://github.com/substrate-systems/evermatter/issues/4365)) ([5d0bde9](https://github.com/substrate-systems/evermatter/commit/5d0bde90d1408cd74abef98329df12f311eae713))

Acceptance unavailable: it is turned off.


## [0.255.2](https://github.com/substrate-systems/evermatter/compare/v0.255.1...v0.255.2) (2026-12-21)


### What's new

- **Stuck photos and documents finish**

  Photos and documents whose text never arrived after they were saved now finish reading\, and one that still cannot be read says so instead of showing as waiting\.

- **Review items open faster**

  Most items in your review list now open quickly on a large memory\, and when one cannot open yet\, your assistant tells you when the next review is due instead of asking you to retry\.

- **Search works after note type changes**

  Searching your sources works again right after you change your note types\, instead of failing until the next save\.


### Bug Fixes

* **media:** finish extraction that the offload write raced, and show failures ([#4329](https://github.com/substrate-systems/evermatter/issues/4329)) ([6a8568a](https://github.com/substrate-systems/evermatter/commit/6a8568a435dd56722741119cd56bb923f3d30dc8))
* open review items fast and refill search after note-type changes ([#4354](https://github.com/substrate-systems/evermatter/issues/4354)) ([aeb9561](https://github.com/substrate-systems/evermatter/commit/aeb956139e4b56c35526636b846b53432e7fd15c))
* **upload:** say a busy gateway is busy when the Cloud line fetches the sender ([#4350](https://github.com/substrate-systems/evermatter/issues/4350)) ([40c8869](https://github.com/substrate-systems/evermatter/commit/40c88691f69a2da80758d8ab1dde7a762fa681d2))


### Performance

* **recall:** dataset value search answers warming instead of waiting after a start; record task 3.3 ([#4356](https://github.com/substrate-systems/evermatter/issues/4356)) ([4b8bcf7](https://github.com/substrate-systems/evermatter/commit/4b8bcf79499c83a64b1d75f6f334fea97b390e3c))

Acceptance unavailable: it is turned off.


## [0.255.1](https://github.com/substrate-systems/evermatter/compare/v0.255.0...v0.255.1) (2026-12-21)


### What's new

- **Unconfirmed saves are reported honestly**

  Where your memory cannot take your confirmation yet\, your assistant now says a save is not confirmed and stays listed\, and you can mark a save as landed from the command line\.

- **Restored pages return to search**

  When you restore a restricted page from the trash\, it returns to search once indexing finishes\.

- **Unknown fields refused even when busy**

  A record with a field its collection lacks is now refused at once\, with the way to add the field\, even while Evermatter is busy\, instead of failing later\.

- **Lookups no longer wait for held saves**

  Looking something up no longer waits for a save that runs in the background\, such as an import\, or that Evermatter is holding for later\.


### Bug Fixes

* **intake:** refuse an unknown or missing record field at the call with the direct call's next step ([#4344](https://github.com/substrate-systems/evermatter/issues/4344)) ([890fafe](https://github.com/substrate-systems/evermatter/commit/890fafed0f67af3e83f99892ca33208bed17a380))
* **reads:** stop waiting for a background save whose outcome its client already holds ([#4340](https://github.com/substrate-systems/evermatter/issues/4340)) ([c6e7a3a](https://github.com/substrate-systems/evermatter/commit/c6e7a3aabe304f63f60349d5c9edae5395f7d460))
* **saves:** close the follow-ups of the saves batch ([#4341](https://github.com/substrate-systems/evermatter/issues/4341)) ([25a7f43](https://github.com/substrate-systems/evermatter/commit/25a7f4328a4608adc099f908e44d5997bd01c280))
* **store:** finish restricted page recovery after indexing ([#4209](https://github.com/substrate-systems/evermatter/issues/4209)) ([a056d4d](https://github.com/substrate-systems/evermatter/commit/a056d4dc58d4c4ec349cf6e1c03bd862a8306297))


### Performance

* **media:** the start-up media scan gives way to a recall in flight ([#4345](https://github.com/substrate-systems/evermatter/issues/4345)) ([f11231a](https://github.com/substrate-systems/evermatter/commit/f11231a69f2149f0d77f0c036de4d88dff092eee))

Acceptance unavailable: it is turned off.


## [0.255.0](https://github.com/substrate-systems/evermatter/compare/v0.254.0...v0.255.0) (2026-12-21)


### What's new

- **Unknown fields are refused at once**

  Evermatter again tells you straight away when a record has a field its collection does not have or lacks a required one\, instead of saving it for later and failing the save\.

- **Dismiss failed saves together**

  Your assistant can give you one link to review and dismiss several failed saves at once\.

- **Failed saves say what to change**

  When a save fails\, your assistant learns where to find it\, what to change and how to send text from a file it cannot reach by name\.

- **Wrong or missing values are caught now**

  A save with a value that is not allowed or a field it needs but lacks is now refused straight away and says what to change\, instead of looking saved and failing later\.

- **Collections listed right after a start**

  Asking for your collections in the first moments after Evermatter starts now lists them\, or names the ones that are not ready yet and says to ask again\, instead of saying you have none\.

- **Record queries answer faster on a large memory**

  Looking up records in a large memory now answers faster and runs out of time less often\.

- **Saves reply sooner on a busy memory**

  Saving to a large memory now replies sooner and is turned away less often when busy\, and a reply leaves out optional tips that would take too long\.

- **A save sent while busy is not lost**

  A save you send while Evermatter is busy now waits its turn or gets an answer\, instead of sometimes going missing without one\.

- **Fewer unrelated preferences**

  Your assistant now brings in your preferences for a subject less often just because one word in your message happens to match them\.

- **Choose the detail in memory reports**

  Choose plain language or technical detail when your assistant tells you what it saved\, found\, or could not finish\.

- **Measured numbers get their own fields**

  Agents are now asked to keep each measured number\, such as a weight or a temperature\, in its own number field named with its unit\, so your records can be compared and added up\.

- **Memory reminders no longer repeat**

  If you use the Evermatter plugin in Claude Code\, installing or updating Evermatter no longer adds a second copy of the save and recall reminders\, and removes one you already have\.

- **Unconfirmed saves are reported as unknown**

  When Evermatter cannot tell whether a change was saved\, your assistant now says the outcome is unknown and checks again\, instead of telling you it failed or reading out an internal reference\.


### Features

* **capture:** save durable material unasked and report it at the owner's chosen detail ([#4323](https://github.com/substrate-systems/evermatter/issues/4323)) ([e1e796d](https://github.com/substrate-systems/evermatter/commit/e1e796d33f6594e79cf0cbd9538d79143926213a))


### Bug Fixes

* **intake:** let the pre-queue field check read a store with many collections ([#4337](https://github.com/substrate-systems/evermatter/issues/4337)) ([a0e515c](https://github.com/substrate-systems/evermatter/commit/a0e515cb8d7fd522211d9af4f6bc4e8612600312))
* **intake:** queue a save whose pre-queue check runs out of time instead of losing it ([#4336](https://github.com/substrate-systems/evermatter/issues/4336)) ([0f8bb3d](https://github.com/substrate-systems/evermatter/commit/0f8bb3ddf7dc65755d30e4487507256bdc184f58))
* **profiles:** select a scored profile by its meaning, not an incidental word ([#4332](https://github.com/substrate-systems/evermatter/issues/4332)) ([cf70771](https://github.com/substrate-systems/evermatter/commit/cf707713a2785c75009a4d574b22e04aa8d775e1))
* **saves:** keep failed saves actionable and preserve original downloads ([#4306](https://github.com/substrate-systems/evermatter/issues/4306)) ([5647e3f](https://github.com/substrate-systems/evermatter/commit/5647e3f293ee039b7afd1ca74849f451dba8e94a))


### Performance

* make record queries and saves answer faster on a large memory ([#4275](https://github.com/substrate-systems/evermatter/issues/4275)) ([231d7ce](https://github.com/substrate-systems/evermatter/commit/231d7ce86630d2263d824208a3d95f9a4218b765))
* **search:** normalize each body-link target once in a family proposal ([#4333](https://github.com/substrate-systems/evermatter/issues/4333)) ([8e56cb3](https://github.com/substrate-systems/evermatter/commit/8e56cb3c2280f09ae59d6792d426f70521817fe6))

Acceptance unavailable: it is turned off.


## [0.254.0](https://github.com/substrate-systems/evermatter/compare/v0.253.2...v0.254.0) (2026-12-20)


### What's new

- **Speaker labels kept when labelling fails**

  Speaker labelling works again on more computers with a graphics card\, and if it fails\, a recording keeps the speaker labels it already had and you see why\.

- **Tracked lists answer with current rows**

  Answers about your tracked lists now use the current rows and say when a date has passed since a row last changed\.

- **Goals follow the work to every project**

  When your assistant moves from one code project to another in the same session\, it can now get the goals of each project\, not only the one it is in at that moment\.

- **Goals you mention are offered as profile lines**

  Your assistant gets a reminder to offer a profile line for a goal you mention and keep it for review if you move on without answering and allow saving\.

- **Agreed follow\-ups come back up**

  Your assistant now brings up things you agreed to do that have no date\, once per conversation\, after it asks you once which of your plans hold your own items\. You can say done\, dropped or later\.


### Features

* **agenda:** bring agreed follow-ups with no date back up in recall ([#4187](https://github.com/substrate-systems/evermatter/issues/4187)) ([98ebe5c](https://github.com/substrate-systems/evermatter/commit/98ebe5cf625c71d5fc243d941f88c2d3c9aec966))
* **profiles:** serve the goals of every repository the work touches, and keep goals stated in chat ([#4252](https://github.com/substrate-systems/evermatter/issues/4252)) ([8975f0a](https://github.com/substrate-systems/evermatter/commit/8975f0a05d1990162ab64a6abd108a435320f9d9))
* **records:** keep answers from Records current at decision time ([#4121](https://github.com/substrate-systems/evermatter/issues/4121)) ([0e6c8db](https://github.com/substrate-systems/evermatter/commit/0e6c8dbd76204726fa781eeff7b1406f7e576e01))


### Bug Fixes

* **media:** let speaker labelling run on a GPU and keep labels it cannot redo ([#4331](https://github.com/substrate-systems/evermatter/issues/4331)) ([a73ad6f](https://github.com/substrate-systems/evermatter/commit/a73ad6f66172f3b6acba1ca76f905fd4eafa07b7))


### Performance

* **store:** background passes give way per owner, with more yields and a bounded import and derived turn ([#4328](https://github.com/substrate-systems/evermatter/issues/4328)) ([a1c8cf3](https://github.com/substrate-systems/evermatter/commit/a1c8cf35b56f7310ec48866728614fb5e579ae3a))

Acceptance unavailable: it is turned off.


## [0.253.2](https://github.com/substrate-systems/evermatter/compare/v0.253.1...v0.253.2) (2026-12-20)


### What's new

- **Recalls stay quick after a restart**

  Asking your assistant to recall something right after Evermatter restarts or after you save notes now answers promptly\, instead of waiting behind work in the background\.

- **Recordings name enrolled voices again**

  Recordings again name the people whose voices you taught Evermatter\. When voices cannot be checked\, the recording\'s page now says so instead of calling every speaker unknown\.

- **Moving a vault to the root tidies Notes**

  Moving a local vault to the root now removes the old Notes index page\, unless some of your notes are limited to certain readers\; then it stays in its Notes folder\.

- **Connected apps use your own note types**

  An app that sees only part of your memory can now save notes of the kinds you defined yourself\, instead of being told those kinds are not supported\.


### Bug Fixes

* **layout:** retire the old Notes index in the vault root move and keep restricted names private ([#4319](https://github.com/substrate-systems/evermatter/issues/4319)) ([0a94748](https://github.com/substrate-systems/evermatter/commit/0a94748d29d45f9df0faf1aebe0e8551d2c76cc6))
* **media:** load the voice embedder so recordings name enrolled voices again ([#4324](https://github.com/substrate-systems/evermatter/issues/4324)) ([2cbaff8](https://github.com/substrate-systems/evermatter/commit/2cbaff8e9606d6b726570465d96cc91e466bf033))
* **packs:** tell a caller whose install answer was lost to make the same call again ([#4318](https://github.com/substrate-systems/evermatter/issues/4318)) ([7b0824d](https://github.com/substrate-systems/evermatter/commit/7b0824d7480adb87023768094cebb5c8db597d97))
* **read-views:** admit vocabulary registries without the read view ([#4317](https://github.com/substrate-systems/evermatter/issues/4317)) ([7fc0fda](https://github.com/substrate-systems/evermatter/commit/7fc0fda10419eae8d3af7e4ab6e7d6d6bf694f6c))
* **request-budget:** follow-up batch of review items from the budget programme ([#4315](https://github.com/substrate-systems/evermatter/issues/4315)) ([8eb8b92](https://github.com/substrate-systems/evermatter/commit/8eb8b92d673aa060a6dc6c889312619019cb6e1b))


### Performance

* background jobs give way to a recall in flight ([#4316](https://github.com/substrate-systems/evermatter/issues/4316)) ([893770d](https://github.com/substrate-systems/evermatter/commit/893770d98adbffef1c7b2f3817dd780967f22d8e))
* **search:** keep store-only relationship filters fast in unit search ([#4312](https://github.com/substrate-systems/evermatter/issues/4312)) ([c6da906](https://github.com/substrate-systems/evermatter/commit/c6da906df717dbcb7957489f37606cc66eb7d1d6))

Acceptance unavailable: it is turned off.


## [0.253.1](https://github.com/substrate-systems/evermatter/compare/v0.253.0...v0.253.1) (2026-12-20)


### What's new

- **Answers stay quick while you save a lot**

  When many notes are saved in a short time\, your assistant now gets its answers from memory faster\, because upkeep after each save waits its turn\.


### Performance

* keep recall quick while background warm-ups run after saves ([#4293](https://github.com/substrate-systems/evermatter/issues/4293)) ([dd5cd2f](https://github.com/substrate-systems/evermatter/commit/dd5cd2fe90e20b4fabe9d1741694a1e6bd69675f))

Acceptance unavailable: it is turned off.


## [0.253.0](https://github.com/substrate-systems/evermatter/compare/v0.252.2...v0.253.0) (2026-12-20)


### What's new

- **Memory lookups finish sooner**

  Your assistant spends less time looking up your memories\.

- **An observation can belong to several kinds**

  Your assistant can find one note under several categories and see which lines are goals\, though searches may miss some results while large libraries update\.

- **Less waiting for memory**

  When you mention several pages in a conversation\, your assistant now waits only once for Evermatter to finish indexing their titles\.


### Features

* **units:** find one observation under several categories ([#4300](https://github.com/substrate-systems/evermatter/issues/4300)) ([1ecae41](https://github.com/substrate-systems/evermatter/commit/1ecae419aa375f9c5e34ebe76dd6e4fa4b683fa7))


### Bug Fixes

* **recall:** keep earlier results when a later read runs out of time ([#4276](https://github.com/substrate-systems/evermatter/issues/4276)) ([166d6ac](https://github.com/substrate-systems/evermatter/commit/166d6ac5e914b25d231dbb98f9b4a1324be521c2))


### Performance

* **recall:** reuse sharing rules while looking up candidates ([#4292](https://github.com/substrate-systems/evermatter/issues/4292)) ([b5b6d0b](https://github.com/substrate-systems/evermatter/commit/b5b6d0b8c3a4248bc27cb0f98b020f75cac0ee2c))

Acceptance unavailable: it is turned off.


## [0.252.2](https://github.com/substrate-systems/evermatter/compare/v0.252.1...v0.252.2) (2026-12-20)


### What's new

- **Request lookup help is clearer**

  The help for looking up a request now points you to its request ID\.


### Bug Fixes

* **cli:** name the request ID in trace help ([#4298](https://github.com/substrate-systems/evermatter/issues/4298)) ([6f2ca6c](https://github.com/substrate-systems/evermatter/commit/6f2ca6ce5c760af59376a53170d56264dd41c7f1))

Acceptance unavailable: it is turned off.


## [0.252.1](https://github.com/substrate-systems/evermatter/compare/v0.252.0...v0.252.1) (2026-12-20)


### What's new

- **A quieter reminder to save**

  In Claude Code\, the reminder to save what matters no longer looks like an error\, and it says where its rules come from\.

- **Transcripts keep words they used to lose**

  When the speech model stops early on a computer with an NVIDIA GPU\, the transcript now keeps the words that it used to lose\, or marks the time where words are missing\.


### Bug Fixes

* **hooks:** show the capture check as feedback and name where its rules come from ([#4287](https://github.com/substrate-systems/evermatter/issues/4287)) ([9f70dcf](https://github.com/substrate-systems/evermatter/commit/9f70dcf5f900916c2ea1cdf0e66ccf464c969a69))
* **media:** read on where the speech model stops early on the GPU ([#4274](https://github.com/substrate-systems/evermatter/issues/4274)) ([6d1a948](https://github.com/substrate-systems/evermatter/commit/6d1a9482faadf2447363902ee55356b35952b852))

Acceptance unavailable: it is turned off.


## [0.252.0](https://github.com/substrate-systems/evermatter/compare/v0.251.0...v0.252.0) (2026-12-19)


### What's new

- **Your decisions and rules are remembered**

  When a question touches something you already decided\, your assistant now sees that decision\, with its date and what it replaced\, and applies it instead of asking you again\.

- **Plain questions find their page**

  Asking a question in your own words\, or putting a phrase in quotation marks\, now finds the right page\, and an outdated page now leads to the one that replaced it\.

- **Searching everything for a name works**

  Searching through all of your notes and files for a name now finishes and shows what it found\, instead of running out of time\.

- **A cut\-short search says so**

  When your assistant runs out of time looking through your memory\, it now says that it could not finish looking\, instead of that nothing was found\.

- **Merge two notes that say the same**

  Ask your assistant to merge two notes that say the same thing\. It keeps one\, moves anything extra into it\, and archives the other with a link to the one you kept\.

- **Hear when an app\'s skill needs an update**

  If the Evermatter skill in an app and Evermatter itself stay on different versions for over a week\, your assistant now tells you once and shows you how to update\.

- **Undo works on lines other pages link to**

  Your assistant can now undo a change even when that removes a line another page links to\, and it tells you which pages lose their link\.

- **Ask first for some subjects**

  You can now tell your assistant to ask before saving anything about one subject\, such as health\, and still save the rest\. Set it once every device sharing your vault has updated\.

- **Notice commitments without dates**

  Your assistant checks your plans when you mention a commitment\, even if you have not set a date\.

- **Saving no longer slows down recall**

  Saving a page no longer makes Evermatter reread your whole vault in the background\, so looking things up stays quick while you work\.

- **Filtering on a new field answers again**

  Filtering or sorting records by a field you added later now works\, and a filter that goes through a link tells your assistant how to ask instead of saying the memory is busy\.

- **Link records by several fields**

  A field in your records can now point at a row that is identified by more than one field\, such as a library and a shelf mark\, and your assistant reads through it like any other link\.

- **Setup works through a linked folder**

  If you point Evermatter at your vault through a linked folder\, setup\, pack choices and reading older recordings now work instead of stopping with an error\.

- **Exact copies of part of a picture**

  On a personal server\, your assistant can give you an exact download of part of a picture and save it separately with a link to the original\.

- **Codex starts with your goals**

  A new Codex session can now begin with your goals and preferences already in view\. Its first answer may take a few seconds longer\.


### Features

* **capture:** let the owner lower saving without asking for one subject ([#4227](https://github.com/substrate-systems/evermatter/issues/4227)) ([4734af8](https://github.com/substrate-systems/evermatter/commit/4734af838fecad010a0546fd425455ccf7d4729c))
* **install:** give Codex the session-start fetch ([#4260](https://github.com/substrate-systems/evermatter/issues/4260)) ([d9de3eb](https://github.com/substrate-systems/evermatter/commit/d9de3ebf24d1bb5a04fe1b47baf3cb8e8e185336))
* **media:** download and save an exact crop of a picture ([#4210](https://github.com/substrate-systems/evermatter/issues/4210)) ([bd0e31c](https://github.com/substrate-systems/evermatter/commit/bd0e31c53d9279ed91015ec6bf575d1794d4eb02))
* **recall:** serve the rules in force on the turn's leads ([#4194](https://github.com/substrate-systems/evermatter/issues/4194)) ([90529fe](https://github.com/substrate-systems/evermatter/commit/90529fe809992b631e058a65815fdf6d5d6499ae))
* **records:** refer to a row by a composite natural key and answer questions through a link ([#4262](https://github.com/substrate-systems/evermatter/issues/4262)) ([915cb9f](https://github.com/substrate-systems/evermatter/commit/915cb9fef08c184e0b066ab249e1267fe47e7465))


### Bug Fixes

* **incidents:** play five capability journeys, and let an undo drop a linked line ([#4258](https://github.com/substrate-systems/evermatter/issues/4258)) ([01e4e04](https://github.com/substrate-systems/evermatter/commit/01e4e04f6ebd1eb282803db62edc9a3dcafae1dd))
* **search:** answer plain questions and lead old pages to their successor ([#4271](https://github.com/substrate-systems/evermatter/issues/4271)) ([88e2b91](https://github.com/substrate-systems/evermatter/commit/88e2b91f49f6adafbaeca3541b051f87a3b193f9))


### Performance

* **activation-index:** apply saves incrementally instead of rereading the catalogue ([#4284](https://github.com/substrate-systems/evermatter/issues/4284)) ([7113c72](https://github.com/substrate-systems/evermatter/commit/7113c728f353b678ee28026ca4b688454ded8b5c))

Acceptance unavailable: it is turned off.


## [0.251.0](https://github.com/substrate-systems/evermatter/compare/v0.250.0...v0.251.0) (2026-12-19)


### What's new

- **Asks which memory to save to**

  With two memories connected and no choice made\, your assistant now asks which one should keep something new\, instead of saving it in whichever one it read last\.


### Features

* **release:** hold a release until a real agent passes the acceptance journeys ([#4257](https://github.com/substrate-systems/evermatter/issues/4257)) ([76a055f](https://github.com/substrate-systems/evermatter/commit/76a055ff49eca5b915e7b5ee409875225e46ef4f))


### Bug Fixes

* ask which memory to save to when several are connected and none is chosen ([#4250](https://github.com/substrate-systems/evermatter/issues/4250)) ([2476785](https://github.com/substrate-systems/evermatter/commit/2476785a855dbae1e76d7174b4679e36beb02534))
* **skills:** let two skill changes conflict only where they edit the same lines ([#4277](https://github.com/substrate-systems/evermatter/issues/4277)) ([b9ad33a](https://github.com/substrate-systems/evermatter/commit/b9ad33a3b19b68355dda6f9ae22a6fcad08d4d47))

Acceptance unavailable: it is turned off.


## [0.250.0](https://github.com/substrate-systems/evermatter/compare/v0.249.1...v0.250.0) (2026-12-19)


### What's new

- **Fewer good saves are turned away**

  A note that links one of your saved skills\, or a recap that only holds something you said\, now saves the first time your assistant sends it\.

- **Skills you can save\, pause and undo**

  Asking your assistant to save a skill now makes one that every assistant can use and that shows up on your next question\, and you can keep it for when you ask by name\, switch it off or undo a change\.

- **Bring in new listens and send playlists**

  On your own Evermatter server\, ask your assistant to pull your latest ListenBrainz listens into your music history\, or to send a list of songs to your music app through a ready import link\.

- **Page counts by topic work again**

  Your assistant can count your pages by topic and by section heading again\, where it used to say the count was unknown\.


### Features

* **records:** refresh listens from a connected source and send lists out ([#4168](https://github.com/substrate-systems/evermatter/issues/4168)) ([9ea0937](https://github.com/substrate-systems/evermatter/commit/9ea0937d956982384a03f37346ad8106b8b54820))
* **skills:** give vault skills a full lifecycle that agents follow ([#4219](https://github.com/substrate-systems/evermatter/issues/4219)) ([8bf6b17](https://github.com/substrate-systems/evermatter/commit/8bf6b17d1f995ebebaeb900809d81a380fa567eb))


### Bug Fixes

* **store:** read no file-mode registry on store-mode reads, and refuse unknown recall candidates ([#4256](https://github.com/substrate-systems/evermatter/issues/4256)) ([aa4a7a4](https://github.com/substrate-systems/evermatter/commit/aa4a7a4ec380e9bbd929cbea534b8d421473228e))


## [0.249.1](https://github.com/substrate-systems/evermatter/compare/v0.249.0...v0.249.1) (2026-12-19)


### What's new

- **Notes can cite saved sources in every vault**

  In vaults that keep their pages at the top level\, a note can now cite a saved source\, links to other notes connect\, and moving a page finishes\.

- **Upkeep waits while you ask**

  After an update or a restart\, background upkeep now pauses while your assistant is getting you an answer\.

- **Packs with many collections finish installing**

  Installing a pack with several collections now goes on each time your assistant asks\, instead of repeating its first answer for ten minutes\.

- **Recall gives standing guidance priority**

  When time is short\, your assistant now looks up your standing guidance before hints about earlier attempts and keeps the context it has already found\.


### Bug Fixes

* **packs:** run every pack call on the vault as it is ([#4269](https://github.com/substrate-systems/evermatter/issues/4269)) ([dd18d87](https://github.com/substrate-systems/evermatter/commit/dd18d87b2723a22d5bbf4ab167b2650f70919ec8))
* **recall:** say how the person's own request resolved on a task refresh ([#4266](https://github.com/substrate-systems/evermatter/issues/4266)) ([5548641](https://github.com/substrate-systems/evermatter/commit/5548641f7f9c20fd9d843e1d683aa03d20a10603))
* **recall:** serve standing guidance first and keep title lookup and widening within budget ([#4248](https://github.com/substrate-systems/evermatter/issues/4248)) ([2960def](https://github.com/substrate-systems/evermatter/commit/2960defa21d52ac6838edf0445f5dd648547f8c5))
* **store:** count a stored page once in a vault without a wrapper folder ([#4270](https://github.com/substrate-systems/evermatter/issues/4270)) ([6895320](https://github.com/substrate-systems/evermatter/commit/68953201dcab68df5edef47fb2c52dfb554c9d8b))
* **store:** keep the replica watch from opening the replica while publication holds it ([#4265](https://github.com/substrate-systems/evermatter/issues/4265)) ([bb65973](https://github.com/substrate-systems/evermatter/commit/bb65973ce6515a165253083a65b33f2312885ac3))


### Performance

* **service:** keep saves and requests ahead of background work ([#4251](https://github.com/substrate-systems/evermatter/issues/4251)) ([4b01bd0](https://github.com/substrate-systems/evermatter/commit/4b01bd0ee816e9b840496b744f1ab3e1f07a18da))


## [0.249.0](https://github.com/substrate-systems/evermatter/compare/v0.248.2...v0.249.0) (2026-12-19)


### What's new

- **Wrong saves are refused at once**

  When Evermatter is busy\, a save that cannot work\, such as a wrong value or a misspelled title\, is refused at once and says what to change\. A page\'s short file name now also finds the page\.

- **Saves no longer wait behind background work**

  Saving no longer waits long while Evermatter tidies up in the background\.

- **Fewer repeated checks with many skills**

  When you keep many saved skills\, your assistant now repeats fewer checks as each turn starts\, which trims a small amount of work\.


### Features

* **headers:** write every internal header under both spellings ([#3866](https://github.com/substrate-systems/evermatter/issues/3866)) ([7236f45](https://github.com/substrate-systems/evermatter/commit/7236f45524a43b364b9e01046138155db5fcbc47))


### Bug Fixes

* refuse at accept what the commit refuses, and keep saves from waiting behind store work ([#4207](https://github.com/substrate-systems/evermatter/issues/4207)) ([e098f4b](https://github.com/substrate-systems/evermatter/commit/e098f4b8ceb1e2490d5194713f00075cfa3bccf1))
* **service:** give an upgrade's stop its own budget and kill a worker that will not exit ([#4261](https://github.com/substrate-systems/evermatter/issues/4261)) ([6741c9a](https://github.com/substrate-systems/evermatter/commit/6741c9a04a1c7468c325afa1390618de8c4d3115))


### Performance

* **skills:** check held skill pages with fewer repeated reads ([#4254](https://github.com/substrate-systems/evermatter/issues/4254)) ([a71f616](https://github.com/substrate-systems/evermatter/commit/a71f6160341bd0bd4ca46668667b43290e6e510c))


## [0.248.2](https://github.com/substrate-systems/evermatter/compare/v0.248.1...v0.248.2) (2026-12-18)


### What's new

- **Pack upgrades keep your edits together**

  When a pack upgrade keeps your edited version of a collection\, it now also keeps the instructions that use it\, and a busy vault asks you to try again instead of reporting a problem\.

- **Saving works on more Windows drives**

  On some Windows drives\, or when the path to your vault was written in a shortened form\, saving could fail every time\. It now saves\.


### Bug Fixes

* **packs:** hold skills with their collection and report a busy store as busy ([#4144](https://github.com/substrate-systems/evermatter/issues/4144)) ([c8c47b8](https://github.com/substrate-systems/evermatter/commit/c8c47b8d33da405ca25919d16d76d547cb5b0cdd))
* **windows:** store large file numbers, resolve the vault path, and load every test module ([#4245](https://github.com/substrate-systems/evermatter/issues/4245)) ([2d0e3d3](https://github.com/substrate-systems/evermatter/commit/2d0e3d31f2a0b3c62681f7292977411e95014607))
* **wording:** call the server the user's memory and knowledge and name the all-cells switch in its chart refusals ([#4198](https://github.com/substrate-systems/evermatter/issues/4198)) ([902b256](https://github.com/substrate-systems/evermatter/commit/902b25673c70279470cae209d533fe3f93858917))


## [0.248.1](https://github.com/substrate-systems/evermatter/compare/v0.248.0...v0.248.1) (2026-12-18)


### What's new

- **Faster keyword recall**

  Keyword searches can rank matching pages faster in large vaults while keeping the same results\.

- **Record lists open faster by name**

  Asking about a list of records by its name now starts answering sooner\, and a slow question about records gets more time to finish before it gives up\.

- **Saves reply faster in large libraries**

  Saving a note\, an observation or a record now replies sooner when you keep many record lists\, because it reads only the lists the save touches\.

- **Quicker checks of offloaded files**

  The background file check no longer rechecks every offloaded file each time\, so it does less work while you use your assistant\.

- **Read\-only memory points to the writable one**

  When a save from the command line reaches a read\-only memory\, the message now names the memory that takes saves instead\.


### Bug Fixes

* **read-only:** keep a rebound vault read-only, and point a refused save at the writable vault ([#4235](https://github.com/substrate-systems/evermatter/issues/4235)) ([49de5a1](https://github.com/substrate-systems/evermatter/commit/49de5a149e84557c69c606ceff483adc1dd25883))
* **read-only:** keep the install manifest on the served vault, and say why a service file is not read ([#4239](https://github.com/substrate-systems/evermatter/issues/4239)) ([f29d672](https://github.com/substrate-systems/evermatter/commit/f29d67261e7b89dddde5e9734f4e40c0bad817f6))
* **read-only:** name only a wait a person can keep, and the folder that is closed ([#4242](https://github.com/substrate-systems/evermatter/issues/4242)) ([69c0afd](https://github.com/substrate-systems/evermatter/commit/69c0afd178c5ab5eea64847b0274aa9828efe644))
* **store:** stop re-settling evicted originals on every sweep ([#4238](https://github.com/substrate-systems/evermatter/issues/4238)) ([ee49f7a](https://github.com/substrate-systems/evermatter/commit/ee49f7a92ed5c593b6d2b29bda6ab83b916df65e))
* **units:** make the withheld move step and its weak-relation step true, and give link names a public helper ([#4232](https://github.com/substrate-systems/evermatter/issues/4232)) ([9246d94](https://github.com/substrate-systems/evermatter/commit/9246d94eae6137e9bb1d7e259f7f1db8e95f56b3))


### Performance

* make record queries, saves and keyword recall faster on large vaults ([#4240](https://github.com/substrate-systems/evermatter/issues/4240)) ([94aa85c](https://github.com/substrate-systems/evermatter/commit/94aa85cf162160908e7d492f1c62b4b562e58c41))


## [0.248.0](https://github.com/substrate-systems/evermatter/compare/v0.247.1...v0.248.0) (2026-12-18)


### What's new

- **Edits that delete a linked line say so**

  When your assistant deletes a line that other notes link to by rewriting a note\'s text\, it now names those notes\, so you hear which links no longer lead anywhere\.

- **Search answers during more updates**

  Search and recall now keep answering during updates that also rebuild how stored notes are kept\, and say when results may be incomplete until the update finishes\.

- **Clear answers from a read\-only memory**

  When your memory is read\-only\, saving a link now says plainly that nothing was saved\, and opening an older recording\'s page says it waits for writes instead of claiming it is gone\.

- **See which memory answered**

  Your assistant now says which memory answered or saved\, and an old memory can stay readable without taking new saves while you move to a new one\.

- **Deleted lines name the links they break**

  When your assistant deletes a line that other notes link to\, it now tells you which notes have links that no longer lead anywhere\.


### Features

* name the vault behind every answer and add a vault read-only mode ([#4038](https://github.com/substrate-systems/evermatter/issues/4038)) ([9b7bae6](https://github.com/substrate-systems/evermatter/commit/9b7bae6f14a88be89cb0690c216b42b07a4eeeb5))


### Bug Fixes

* say plainly when a read-only memory refuses, and close the read-only mode's remaining gaps ([#4231](https://github.com/substrate-systems/evermatter/issues/4231)) ([ed97ec5](https://github.com/substrate-systems/evermatter/commit/ed97ec5bf5c30089b88f3572ece7e91f63002cef))
* **search:** keep answering when an update also rebuilds stored notes ([#4224](https://github.com/substrate-systems/evermatter/issues/4224)) ([68a0f5e](https://github.com/substrate-systems/evermatter/commit/68a0f5eafee930cb3e05d6e94681d064d5ff1e0f))
* **units:** name the linking pages when a text edit drops or retires a linked line ([#4228](https://github.com/substrate-systems/evermatter/issues/4228)) ([9f1950d](https://github.com/substrate-systems/evermatter/commit/9f1950dfb90b019417a7028d78f25b28478546ee))
* **units:** name the pages whose links a removed line breaks ([#4226](https://github.com/substrate-systems/evermatter/issues/4226)) ([0b6c339](https://github.com/substrate-systems/evermatter/commit/0b6c33982cc6be9a9e9ee61f4a1e7f79bcdba883))


## [0.247.1](https://github.com/substrate-systems/evermatter/compare/v0.247.0...v0.247.1) (2026-12-18)


### What's new

- **Vaults work on btrfs disks**

  Creating a vault and saving notes or records now works on Linux computers whose disk uses btrfs\, such as Fedora and openSUSE\, where it used to fail saying a folder had changed\.

- **Automatic updates on Linux**

  If an automatic update fails\, Evermatter can now restore your previous version even when its packages are no longer available\.

- **A fresh backup on request**

  If a backup is already running when you request one\, Evermatter waits up to two hours for it to finish and then takes a fresh backup\.

- **Moving a note line into a profile asks first**

  When your assistant moves or copies a line into your profile\, it shows you the exact change before saving and tells you if part of it could not be shown\.

- **Search keeps answering during updates**

  Search and recall keep answering while Evermatter re\-reads your pages after an update and tell you when results may be incomplete\.

- **Memory returns when you turn it back on**

  After you set your assistant\'s memory involvement to off and later turn it back on\, it uses your memory again within a few minutes\, even if your computer\'s clock was changed meanwhile\.

- **Your saving setting covers shown files**

  When you set your assistant to ask before saving\, or not to save on its own\, it no longer keeps a screenshot or document you show it without asking\.


### Bug Fixes

* **capture:** let an advisory or off capture setting outrank the keep-unasked instruction ([#4201](https://github.com/substrate-systems/evermatter/issues/4201)) ([1e7b566](https://github.com/substrate-systems/evermatter/commit/1e7b566aacfc08f7a222782e98c96c8e1ab5c465))
* **hooks:** let a saved Off ask again after the clock is set back, and mark nothing shown under off ([#4129](https://github.com/substrate-systems/evermatter/issues/4129)) ([6381d8e](https://github.com/substrate-systems/evermatter/commit/6381d8e188de95bb48b0fdeafb25f8537e5bcd2f))
* **search:** keep search and recall available during parser upgrades ([#4208](https://github.com/substrate-systems/evermatter/issues/4208)) ([d8fb65f](https://github.com/substrate-systems/evermatter/commit/d8fb65f8a095b6d6ce8caea3189307429956d922))
* speed and reliability follow-ups (backup wait, replica cancel, catalogue limit, kept-save guidance) ([#4216](https://github.com/substrate-systems/evermatter/issues/4216)) ([eecc0e5](https://github.com/substrate-systems/evermatter/commit/eecc0e59f5b7a4ab5e573f9c11d549a90fe5e19f))
* **units:** name the next step when a relocation preview withholds a page ([#4223](https://github.com/substrate-systems/evermatter/issues/4223)) ([cbc9762](https://github.com/substrate-systems/evermatter/commit/cbc9762f375a5bade8ef561f284e913a4a9bc3a1))
* **units:** preview moves and embeds before adding lines to profiles ([#4195](https://github.com/substrate-systems/evermatter/issues/4195)) ([f652048](https://github.com/substrate-systems/evermatter/commit/f652048428bfe53b3d262a8d3de736b93d780744))
* **upgrade:** restore the installed launcher from a verified offline copy ([#4200](https://github.com/substrate-systems/evermatter/issues/4200)) ([2e00afe](https://github.com/substrate-systems/evermatter/commit/2e00afe52b5528e56451b42be934862a5bec2c7d))
* **vault:** list a held folder through a fresh open so btrfs sees new files ([#4225](https://github.com/substrate-systems/evermatter/issues/4225)) ([c691b9f](https://github.com/substrate-systems/evermatter/commit/c691b9f575523e676a47ff36ab768b648d20425e))


## [0.247.0](https://github.com/substrate-systems/evermatter/compare/v0.246.0...v0.247.0) (2026-12-17)


### What's new

- **Search works after a fresh install again**

  A fresh install with the lightweight search option no longer fails to start search because of a new release of a library it uses\.

- **Skills with long descriptions are now listed**

  A skill whose details at the top of its page run long is now listed in your apps instead of being held back\.

- **Requests get time during scheduled cleanup**

  Scheduled cache cleanup can pause between files to give your active requests time to run\.

- **One broken skill no longer hides the others**

  A skill with a mistyped date or other unusual details no longer stops your other skills from loading in Claude\, and checking your notes now says which skill is left out and what to change\.

- **Reading a page by its title no longer hangs**

  While memory is still listing page titles\, asking for a page by its title now answers within seconds or tells your assistant to try again shortly\, instead of hanging until the request fails\.

- **Recall keeps working with a plain text note**

  When your assistant sends a plain text note where Evermatter expects a conversation\, Evermatter ignores the note and looks up your question\.

- **Fewer interruptions after saves**

  While Evermatter updates a large vault after a save\, your assistant can keep using the last available list of topics\.

- **See and hear an exact moment**

  When Evermatter runs on your own computer\, your assistant can show the exact video frame at a time you name\, and measure\, picture and play back a stretch of a recording\'s sound\.

- **Chat apps keep what you show them**

  When you let your assistant save without asking\, a screenshot\, attachment or document you show it is now kept in your memory as it is\, in chat apps too\.

- **Claude Code reads large photos up close**

  Claude Code can now read a large photo or scan at full detail\, piece by piece\, without losing its connection\, and every piece keeps each pixel unchanged\.

- **Your goals arrive when a session starts**

  In Claude Code\, a new or compacted session now starts with your goals and memory overview\, so the first answer already follows them\.


### Features

* **hooks:** deliver session context at session start, goals first within the client's cap ([#4186](https://github.com/substrate-systems/evermatter/issues/4186)) ([760263d](https://github.com/substrate-systems/evermatter/commit/760263d06ae4962a3ff721ebb8dd7a7e89f437b3))
* **media:** read the exact frame and a recording's sound, and play a range through a link ([#4106](https://github.com/substrate-systems/evermatter/issues/4106)) ([bd4d7cc](https://github.com/substrate-systems/evermatter/commit/bd4d7cc417ee72ba88a78c2232fd5e23882fe1d6))
* **tools:** keep files the person shows, unasked, on every client ([#4188](https://github.com/substrate-systems/evermatter/issues/4188)) ([86f6cfd](https://github.com/substrate-systems/evermatter/commit/86f6cfd03663d39e79206a6e3b823f13e1be451e))


### Bug Fixes

* **curation:** record the time each relocation step takes ([#4205](https://github.com/substrate-systems/evermatter/issues/4205)) ([75a6b60](https://github.com/substrate-systems/evermatter/commit/75a6b60eb8fec31f43ffd83a4a1055cc74d0909e))
* **deps:** keep tokenizers below 1.0 for the ONNX and CLIP encoders ([#4218](https://github.com/substrate-systems/evermatter/issues/4218)) ([da67903](https://github.com/substrate-systems/evermatter/commit/da6790339abe58d25d2dae47f68e03a508a22e03))
* **media:** keep Claude Code connected and its image tiles exact ([#4174](https://github.com/substrate-systems/evermatter/issues/4174)) ([0a4ede4](https://github.com/substrate-systems/evermatter/commit/0a4ede4213765c7943a4a55fcbd7d2ab3a509aa9))
* **media:** keep the offload scan on its projection when a page's binding does not resolve ([#4193](https://github.com/substrate-systems/evermatter/issues/4193)) ([cd0b411](https://github.com/substrate-systems/evermatter/commit/cd0b4113f432f87dd1a6e6f54601181cf2657ca1))
* **media:** name the tile side a call may use and how long a download link lasts ([#4202](https://github.com/substrate-systems/evermatter/issues/4202)) ([4b5049d](https://github.com/substrate-systems/evermatter/commit/4b5049d8d813ab79775f158cef8eeebe83cc2597))
* **read:** answer a title lookup within the request budget instead of building the title index ([#4158](https://github.com/substrate-systems/evermatter/issues/4158)) ([a18cab2](https://github.com/substrate-systems/evermatter/commit/a18cab27c4e9b591741898d72b4e3f592a4f2f53))
* **recall:** answer when a client sends the conversation as text ([#4204](https://github.com/substrate-systems/evermatter/issues/4204)) ([ed7d7df](https://github.com/substrate-systems/evermatter/commit/ed7d7df9778cb6f5c1f93257d1c82b7da7fc77b0))
* **skills:** bound skill headers, share list snapshots and join REST activation timings ([#4214](https://github.com/substrate-systems/evermatter/issues/4214)) ([c8a9760](https://github.com/substrate-systems/evermatter/commit/c8a97600ccf876374f2fe23a4daa344c4c661ac4))
* **skills:** keep malformed skills from hiding the list ([#3983](https://github.com/substrate-systems/evermatter/issues/3983)) ([8eb0cb2](https://github.com/substrate-systems/evermatter/commit/8eb0cb2fc3c30cee755e615fdb773eab895541be))
* **store:** finish the review follow-ups of the background upkeep fixes ([#4199](https://github.com/substrate-systems/evermatter/issues/4199)) ([01023ed](https://github.com/substrate-systems/evermatter/commit/01023ed64582438a6cc858a3938dbb93b98422cc))
* **store:** keep background repairs and media scans from crowding out saves ([#4215](https://github.com/substrate-systems/evermatter/issues/4215)) ([dbab58f](https://github.com/substrate-systems/evermatter/commit/dbab58fc5ac8856f80aef6047ecd7bed3286a4e5))
* **store:** let cache cleanup yield and finish pending recall ([#4211](https://github.com/substrate-systems/evermatter/issues/4211)) ([b58582b](https://github.com/substrate-systems/evermatter/commit/b58582be0d83db4b793bb0c73d837547098e1c7a))


### Performance

* **lexstore:** read page signatures in bounded batches ([#4189](https://github.com/substrate-systems/evermatter/issues/4189)) ([6db0e70](https://github.com/substrate-systems/evermatter/commit/6db0e701c9caf29b0615ecba1f794bd59b88676a))
* **search:** skip unused passage scans for cited audio ([#4206](https://github.com/substrate-systems/evermatter/issues/4206)) ([a4159a2](https://github.com/substrate-systems/evermatter/commit/a4159a27ee2e3eb26d286a7f121adbd51288f6bf))
* **store:** limit resolver waits and update the catalogue in the background ([#4164](https://github.com/substrate-systems/evermatter/issues/4164)) ([e4d8df5](https://github.com/substrate-systems/evermatter/commit/e4d8df5554f1404f0e684af2e05e45d8a0627e89))


## [0.246.0](https://github.com/substrate-systems/evermatter/compare/v0.245.0...v0.246.0) (2026-12-15)


### What's new

- **Codex memory hooks stay as you set them**

  Setting up memory for Codex again no longer rewrites hooks you already set up correctly\, keeps your Windows setup when run on another computer\, and stops your own Python add\-ons from interfering\.

- **Plans are saved on the first try more often**

  When a new plan item has several problems\, Evermatter names all of them at once\, so your assistant can fix them together instead of failing one problem at a time\.

- **Vault copy of your lists stays current**

  On a busy vault\, the copy of your lists and records kept in your vault folder now stays up to date while you keep saving\, instead of waiting for a quiet moment\.

- **Saves wait less during cleanups**

  Saves wait less while other writes and cleanups run\, and a path\-name cleanup that meets a busy vault stops with what it moved instead of an unknown result\.

- **Recordings in two languages read better**

  When Evermatter runs on your own Windows or Linux computer with an NVIDIA graphics card\, a recording with long stretches in two languages is written in each stretch\'s own language when you name both\.

- **Saved links show the site\'s comment count**

  A link you save with its downloaded details now keeps the whole discussion\, and tells you how many comments the site states beside how many were kept\.

- **Corrections about a page reach it**

  When your assistant looks something up\, it now also sees what other pages say about it\, such as a correction you saved on another page\, and summaries keep the names of linked pages\.

- **A wrong note name is caught at once**

  If your assistant adds a line to a note that does not exist\, or changes a profile without your review\, it now hears so right away\, with the closest note titles\, instead of after a delay\.

- **Saves and lookups stay quick on large vaults**

  On a large vault\, a save no longer makes the next save or link lookup reread every page\, and background upkeep no longer keeps saves waiting while it retries\.

- **Notes that cite private pages stay private**

  When you keep a category such as health private\, Evermatter also keeps notes and records that cite a page with that label private\.


### Features

* **cloud:** offer upload and download tools on every cell behind one switch ([#4171](https://github.com/substrate-systems/evermatter/issues/4171)) ([d230b11](https://github.com/substrate-systems/evermatter/commit/d230b113355b5c63da705cf5b4205600268efbec))
* keep notes private when they cite classified material ([#3989](https://github.com/substrate-systems/evermatter/issues/3989)) ([7352e29](https://github.com/substrate-systems/evermatter/commit/7352e29c993551bc6fbde8cb1bb0b9aebc53e84e))
* **media:** read a recording that switches language in each language it speaks ([#4182](https://github.com/substrate-systems/evermatter/issues/4182)) ([e7451f3](https://github.com/substrate-systems/evermatter/commit/e7451f32489dfdffac6dec7b253461cf2b9b872c))


### Bug Fixes

* **agenda:** bound the whole call, tell the listener's own refusal apart, and guard loaders on every pull request ([#4172](https://github.com/substrate-systems/evermatter/issues/4172)) ([feb5001](https://github.com/substrate-systems/evermatter/commit/feb5001bf5e5110dc3a930a45fc22cd79eccbd46))
* **install-hook:** keep Codex hooks isolated and leave an owner's wiring as written ([#4178](https://github.com/substrate-systems/evermatter/issues/4178)) ([478521c](https://github.com/substrate-systems/evermatter/commit/478521c1a6cc00aeb099fc87d57c60d479c001a4))
* **link-capture:** keep a post's whole discussion by default and state the site's comment count ([#4165](https://github.com/substrate-systems/evermatter/issues/4165)) ([ed08944](https://github.com/substrate-systems/evermatter/commit/ed08944b0b3753a466a0da1c4075d7e7f4d5a1d1))
* **memory:** refuse an unknown target note at call time, naming the closest titles ([#4169](https://github.com/substrate-systems/evermatter/issues/4169)) ([38b43c5](https://github.com/substrate-systems/evermatter/commit/38b43c5a508d2b3612d6c16d3acfb84ca13369a2))
* **recall:** let a fact saved on another page reach the subject it is about ([#4177](https://github.com/substrate-systems/evermatter/issues/4177)) ([68248b7](https://github.com/substrate-systems/evermatter/commit/68248b7b2d4f5e56ea1b73a89b10740ce5ef104d))
* **store:** publish the collection replica between store-thread turns ([#4154](https://github.com/substrate-systems/evermatter/issues/4154)) ([32c4fff](https://github.com/substrate-systems/evermatter/commit/32c4fffba0b64041a321ac04d06de7453fca08ff))
* **store:** stop background upkeep from stalling tool calls on large vaults ([#4175](https://github.com/substrate-systems/evermatter/issues/4175)) ([bd82e39](https://github.com/substrate-systems/evermatter/commit/bd82e39634990711401ab97a50cd0bfff48f959b))
* **store:** the owner's saves and check-only moves stop holding the store ([#4147](https://github.com/substrate-systems/evermatter/issues/4147)) ([e666dcd](https://github.com/substrate-systems/evermatter/commit/e666dcd533352d4a14f3873e385ad92857438bb2))
* **vault:** keep move refusal diagnostics as a field and tidy the refusal text ([#4167](https://github.com/substrate-systems/evermatter/issues/4167)) ([69cd83a](https://github.com/substrate-systems/evermatter/commit/69cd83ae0cd8be58b8003ce34c52f658fcec402f))
* **vault:** stop a note named X.md.md from reserving its original's name ([#4170](https://github.com/substrate-systems/evermatter/issues/4170)) ([c63ff95](https://github.com/substrate-systems/evermatter/commit/c63ff951ce473cab9be3a3350c142c2378c1f681))
* **writes:** make four write refusals name everything the next call needs ([#4190](https://github.com/substrate-systems/evermatter/issues/4190)) ([26d41b9](https://github.com/substrate-systems/evermatter/commit/26d41b98114d8c015f999d2f4d31cef1ff6880d4))


### Performance

* **activation:** stop repeating unchanged work on each context activation ([#4176](https://github.com/substrate-systems/evermatter/issues/4176)) ([0ccc900](https://github.com/substrate-systems/evermatter/commit/0ccc9007fdf0b3e5bcd40965e7ed9c7ab72404b2))
* cut per-row SQLite calls from the owner activation path ([#4192](https://github.com/substrate-systems/evermatter/issues/4192)) ([2c95638](https://github.com/substrate-systems/evermatter/commit/2c956388168278702e560f04598afa346c09bd79))
* **egress:** skip full-release receipt rows for an unrestricted owner under an empty policy ([#4183](https://github.com/substrate-systems/evermatter/issues/4183)) ([434e820](https://github.com/substrate-systems/evermatter/commit/434e820e2efbc29124701335597e4e98be676f26))


## [0.245.0](https://github.com/substrate-systems/evermatter/compare/v0.244.0...v0.245.0) (2026-12-14)


### What's new

- **Updates no longer fail while busy**

  Installs and restarts no longer fail while Evermatter is busy\. They pause its background work briefly\, and if that work cannot pause\, the update waits for its next run\.

- **Saves stay fast after a move**

  Saving stays quick after you move an attachment or while background work runs\, and background work no longer skips pages you can see\.

- **Older pages with unusual names open again**

  Pages that an older version named with a character such as a full\-width colon open and show up in search and lists again\, and your assistant can rename such a page to a safe name\.

- **Older recordings keep speaker names**

  Adding speaker labels or timestamps to your older recordings now carries on past a silent one\, and adding timestamps now leaves alone a recording whose speakers you named\, so their names stay\.

- **Clearer name for merging duplicates**

  The built\-in skill that merges duplicate and outdated notes is now called merge instead of defrag\. You can still ask for it in your own words\.

- **Answers to the project question stick**

  When your assistant asks whether a new page belongs to its project and you say it does\, that answer is now saved for pages that list their projects\, instead of being refused\.

- **Clearer reasons when a file is refused**

  When Evermatter cannot take a video you saved with a link\, it now tells you why\, and whether trying again will help\.

- **Scripts read your agenda without a saved key**

  A script on your computer can now fetch your whole agenda without a saved access key\, and the short\-lived access it uses ends as soon as the answer arrives\.

- **One broken page no longer stops saves**

  A page with a typing mistake at its top no longer stops every save\; your other pages save as usual\, and a save to that page says which line to fix\.

- **A service can read only your own memory**

  A service can now read only the notes you mark as your memory\, but the mark also limits other apps\, new notes take a moment to show\, and an older version starts only after you remove the mark\.

- **Links are ready sooner after a big import**

  After you bring in a large folder\, the links between your notes are ready much sooner\.


### Features

* **agenda:** let the agenda command open its own expiring session when no token file is set ([#4141](https://github.com/substrate-systems/evermatter/issues/4141)) ([6dd9351](https://github.com/substrate-systems/evermatter/commit/6dd9351835c3d4be44dfcebc13c3e783e2561919))
* **plugins:** describe Evermatter as memory and knowledge, and rename the defrag skill to evermatter-merge ([#4148](https://github.com/substrate-systems/evermatter/issues/4148)) ([c7ff9be](https://github.com/substrate-systems/evermatter/commit/c7ff9be74190e59b8a5e8ec465186447f2af34eb))
* **prominence:** publish where each assistant keeps its instructions as data ([#4150](https://github.com/substrate-systems/evermatter/issues/4150)) ([e581dc8](https://github.com/substrate-systems/evermatter/commit/e581dc8fc56679767afc96981f2a375b8292452c))
* **service:** owner-memory read view and guarded note operations ([#4117](https://github.com/substrate-systems/evermatter/issues/4117)) ([8cf2aa1](https://github.com/substrate-systems/evermatter/commit/8cf2aa1468af92dc2225b1e24529e0cee928f032))


### Bug Fixes

* **bench:** ask the host's disk admission before an outcome run writes ([#4163](https://github.com/substrate-systems/evermatter/issues/4163)) ([dcd5304](https://github.com/substrate-systems/evermatter/commit/dcd5304cdf5d5c7eabf08c636fb62904076ed8ba))
* **graph:** finish the index once after a large import ([#4145](https://github.com/substrate-systems/evermatter/issues/4145)) ([6cc6679](https://github.com/substrate-systems/evermatter/commit/6cc667924eff073ee54b45600e2895c0cee4c1ef))
* **link-capture:** say why a file saved with a link was refused ([#4155](https://github.com/substrate-systems/evermatter/issues/4155)) ([96086d0](https://github.com/substrate-systems/evermatter/commit/96086d0ced6259a9a9a896cc9d8ecc9cb1aba7df))
* **names:** reach notes whose file names NFKC makes unsafe, and rename one by moving it onto itself ([#4136](https://github.com/substrate-systems/evermatter/issues/4136)) ([ca96cb6](https://github.com/substrate-systems/evermatter/commit/ca96cb62de82eb35bb682cd9c94a7a757797f366))
* **review:** let the ownership keep call decide pages that list their projects ([#4143](https://github.com/substrate-systems/evermatter/issues/4143)) ([c5c3f45](https://github.com/substrate-systems/evermatter/commit/c5c3f4587a3bb90c605c718b103839db7d4b89f1))
* **service:** explain a skipped hashed lock and keep refreshing releases without locks ([#4152](https://github.com/substrate-systems/evermatter/issues/4152)) ([2651b41](https://github.com/substrate-systems/evermatter/commit/2651b41f632e89b761ee80e52427da12258e9395))
* **service:** let a managed stop drain background work instead of refusing ([#4162](https://github.com/substrate-systems/evermatter/issues/4162)) ([dffc988](https://github.com/substrate-systems/evermatter/commit/dffc988250ec95017417b349bd6fe49ca0e27275))
* **speech:** keep the pinned language and speaker names when recordings are read again ([#4160](https://github.com/substrate-systems/evermatter/issues/4160)) ([235e6bf](https://github.com/substrate-systems/evermatter/commit/235e6bf81f7e16912e0c3d633b14e07870dbe88e))
* **store:** keep kept view decisions across bookkeeping writes and derive withheld builds by the delta ([#4159](https://github.com/substrate-systems/evermatter/issues/4159)) ([ea17142](https://github.com/substrate-systems/evermatter/commit/ea17142e3d666db841344923233ce549b2f67dea))
* **store:** one unparseable page no longer blocks every governed write ([#4151](https://github.com/substrate-systems/evermatter/issues/4151)) ([f5ed66c](https://github.com/substrate-systems/evermatter/commit/f5ed66c7d0e18b4d29e0f13043304618700c8890))
* **vault:** keep a moved capture's claims and name what to change when its move refuses ([#4153](https://github.com/substrate-systems/evermatter/issues/4153)) ([d455baa](https://github.com/substrate-systems/evermatter/commit/d455baaa06c86020632a82027d1ac8b1ce6ef24c))


## [0.244.0](https://github.com/substrate-systems/evermatter/compare/v0.243.0...v0.244.0) (2026-12-14)


### What's new

- **Settings say what they could not check**

  When your assistant shows your memory settings and part of the status could not be checked in time\, it now says so\, instead of counting that part as something that needs your attention\.

- **Managed installs follow your package mirror**

  Managed installs and upgrades now install exactly the dependency versions each release was tested with\, through your package mirror when one is set up\.

- **Move files to the vault root**

  If you run Evermatter on your own computer\, you can move your files out of the Knowledge Base folder\, check that your links and access rules survived\, and move them back if needed\.

- **Corrected image text is searchable**

  When your assistant or you correct a misread word in a photo or scan\, searches now find the corrected word\, and earlier corrections stay on the page\.

- **Your assistant sees why a save was busy**

  When memory turns a save away as busy\, your assistant can now see what memory was busy with and for how long\, so it can tell a short wait from a stuck one\.

- **Edits stay quick beside your own files**

  Editing a page now stays quick after you or another app add or change Markdown files in your vault\, instead of slowing down as the vault grows\.

- **More vaults finish the storage upgrade**

  Upgrading a vault that keeps its pages at the top level\, not in a separate folder\, now finishes instead of stopping at its last check and leaving the vault as it was\.

- **Reads with many sharing rules no longer wait**

  Looking up your records in a workspace with many sharing rules no longer waits behind running saves\. If the rules are too large to check in time\, the lookup says so\.

- **Settings replies no longer hang**

  Asking your assistant about your memory settings no longer waits without limit while Evermatter is busy\, and it says when it could not count everything waiting for your review\.

- **Context leaves out duplicate files**

  Your assistant\'s context no longer picks up sync conflict copies\, linked or duplicate files\, or protected files\, and it no longer follows a folder link\, on Windows as well\.

- **Searches answer on time while ranking is busy**

  When the part that sorts results best is still starting or busy\, a search now answers on time in its usual order and says so\, instead of making you wait\.

- **New collections are made while you search**

  Creating a new collection now goes through while your assistant is reading or searching your records\, instead of failing as busy\.

- **Shared and cleanup reads no longer wait**

  Looking up your records through a shared access session\, or in a workspace where a page was deleted or is being deleted\, no longer waits behind saves that are still running\.

- **Your whole agenda for your own scripts**

  A script on your computer can now run the evermatter agenda command to fetch your whole agenda in one go\, with every open item and what could not be checked\, so your own tools can sort and remind you\.


### Features

* **agenda:** let a script read the whole agenda from the running service ([#4107](https://github.com/substrate-systems/evermatter/issues/4107)) ([2e2197d](https://github.com/substrate-systems/evermatter/commit/2e2197dfc199a0a075228e7b4b65aecc76daa053))
* **layout:** move and verify a vault at its root ([#4114](https://github.com/substrate-systems/evermatter/issues/4114)) ([4d3ea91](https://github.com/substrate-systems/evermatter/commit/4d3ea91a49d067e020f3ceb930285ab7643157d1))
* **media:** keep readings of image regions and search their current text ([#4116](https://github.com/substrate-systems/evermatter/issues/4116)) ([3fe0823](https://github.com/substrate-systems/evermatter/commit/3fe08231506bdc675bbc33f0dbbd78dd3aba1546))


### Bug Fixes

* **agenda:** keep the census's own refusals and unknowns, and print on any console ([#4133](https://github.com/substrate-systems/evermatter/issues/4133)) ([ec4bce0](https://github.com/substrate-systems/evermatter/commit/ec4bce03f461996151dffb1678a0d8322c933556))
* **budget:** show which stage ran past the deadline and keep the reserve for every count ([#4140](https://github.com/substrate-systems/evermatter/issues/4140)) ([c5caf55](https://github.com/substrate-systems/evermatter/commit/c5caf55f8aa343b2491417dd73401a1f7f2f26a7))
* **records:** serve delegated sessions and lifecycle markers on the snapshot route ([#4120](https://github.com/substrate-systems/evermatter/issues/4120)) ([7559387](https://github.com/substrate-systems/evermatter/commit/75593870feb27a78c0643f3e77bd27c68bccf911))
* **records:** serve reads under a policy the bounded check cannot prove on the snapshot route ([#4135](https://github.com/substrate-systems/evermatter/issues/4135)) ([a0bc43f](https://github.com/substrate-systems/evermatter/commit/a0bc43f2ba32313dfc3d7b02140ff653dd44dedb))
* **search:** answer on time when the reranker is cold or busy, and show slow-call CPU ([#4126](https://github.com/substrate-systems/evermatter/issues/4126)) ([bfcce91](https://github.com/substrate-systems/evermatter/commit/bfcce919a38623f08719554a51ff797ec58248e7))
* **settings:** count review items under the request deadline ([#4130](https://github.com/substrate-systems/evermatter/issues/4130)) ([4b42892](https://github.com/substrate-systems/evermatter/commit/4b4289212397f983e03b6f1711472218a1537145))
* **store:** let a create wait for the reads that borrow the store ([#4124](https://github.com/substrate-systems/evermatter/issues/4124)) ([af84cad](https://github.com/substrate-systems/evermatter/commit/af84cad6167c6344e35e7451d2497d4a5bcc7e54))
* **store:** migrate root-layout vaults and keep page edits off the full link rebuild ([#4137](https://github.com/substrate-systems/evermatter/issues/4137)) ([7d2db3c](https://github.com/substrate-systems/evermatter/commit/7d2db3cfebc407219d67d2667dee93d28f689621))
* **store:** say what held the store when a save or read is refused busy ([#4125](https://github.com/substrate-systems/evermatter/issues/4125)) ([a76bd6f](https://github.com/substrate-systems/evermatter/commit/a76bd6fca95a75bdbf2eb781f864b87d208d69d8))


### Performance

* **service:** defer reranker loading and pin managed Linux installs ([#4063](https://github.com/substrate-systems/evermatter/issues/4063)) ([78a5603](https://github.com/substrate-systems/evermatter/commit/78a5603a10d4ff3f02e9c6187352410f19a98cc4))
* **skills:** open no page for a cold skills listing's readability proof ([#4139](https://github.com/substrate-systems/evermatter/issues/4139)) ([70d38be](https://github.com/substrate-systems/evermatter/commit/70d38be16bb4f979f997f88c416c6c7482160faa))
* **skills:** stop deciding each listed skill's release again on every request ([#4128](https://github.com/substrate-systems/evermatter/issues/4128)) ([62c1478](https://github.com/substrate-systems/evermatter/commit/62c14787195fb44d3d83d26d395b8ffa93874d57))
* **store:** share one corpus walker and build the guarded listing cache, serving nothing yet ([#4104](https://github.com/substrate-systems/evermatter/issues/4104)) ([272985f](https://github.com/substrate-systems/evermatter/commit/272985fea09f13f6e027dfd11fd8809ce9ee0453))


## [0.243.0](https://github.com/substrate-systems/evermatter/compare/v0.242.0...v0.243.0) (2026-12-14)


### What's new

- **Your recordings keep their language**

  Adding speaker labels or times to an older recording now reads it in the language you chose for it\, instead of guessing the language again\.

- **Saved Markdown files move more reliably**

  Moving a saved Markdown file now also works in vaults with stricter controls\, and when a move cannot go ahead\, your assistant names the file to fix\.

- **Notes on profile pages save again**

  Notes your assistant adds to a profile page now save after you see the preview\, instead of being turned away each time\.

- **A move keeps the original with its note**

  When you merge folders or move a note about a saved Markdown file\, the original file now moves with the note\.

- **Install a pack from a zip file**

  You can now ask your assistant to install a pack from a zip file\, and to switch it off\, upgrade it or share one of your own later\.

- **Messages in your name follow your skills**

  When you ask an assistant connected to Evermatter to write a message in your name\, it is now asked to check your memory first\, so a writing skill you saved can shape the first draft\.

- **More commitments fit in your agenda**

  When your agenda runs short of room\, it keeps your dated commitments in view and shortens long lists of plan names to a count instead\.


### Features

* **packs:** install and upgrade reusable domain packs ([#3977](https://github.com/substrate-systems/evermatter/issues/3977)) ([52b9291](https://github.com/substrate-systems/evermatter/commit/52b9291a72a5f7b75e436220ab7eef6786e5002e))


### Bug Fixes

* **governance:** close a dropped receipt connection only after its last user releases it ([#4118](https://github.com/substrate-systems/evermatter/issues/4118)) ([f6bad49](https://github.com/substrate-systems/evermatter/commit/f6bad499744c0d5472c47012d577fe3eb1913027))
* **governance:** never keep the governance store in rollback mode after a refused WAL switch ([#4108](https://github.com/substrate-systems/evermatter/issues/4108)) ([e5b7cb6](https://github.com/substrate-systems/evermatter/commit/e5b7cb6f999422ac55d5666d9e4ecc58664473ed))
* **plugins:** keep the former name out of the directory packages and refuse it at build ([#4112](https://github.com/substrate-systems/evermatter/issues/4112)) ([871ded2](https://github.com/substrate-systems/evermatter/commit/871ded28ff792abdf59e014d182f10a8de38a53e))
* **recall:** keep dated agenda rows by counting name lists first ([#4065](https://github.com/substrate-systems/evermatter/issues/4065)) ([8a43fb8](https://github.com/substrate-systems/evermatter/commit/8a43fb891b4812701ee8e70e1f4b6afba2fcd84d))
* **saves:** leave a failure a week old out of the unsettled list too ([#4102](https://github.com/substrate-systems/evermatter/issues/4102)) ([10a4233](https://github.com/substrate-systems/evermatter/commit/10a4233ac236da1783e408332a5fe6fa185c94c2))
* **server:** ask for a recall before writing anything in the user's name ([#4100](https://github.com/substrate-systems/evermatter/issues/4100)) ([275605b](https://github.com/substrate-systems/evermatter/commit/275605bb5bbf5c4e9e7e4a4b8404404224332c2c))
* **speech:** keep a recording's pinned language when it is relabelled ([#4119](https://github.com/substrate-systems/evermatter/issues/4119)) ([c635ccf](https://github.com/substrate-systems/evermatter/commit/c635ccf072f2cffff8397b803501ddd4a575d774))
* **store:** keep a failed create's retry interval under requests, and measure creates for release ([#4101](https://github.com/substrate-systems/evermatter/issues/4101)) ([7d1c52f](https://github.com/substrate-systems/evermatter/commit/7d1c52fca63ed6295c979a2a81b18c444f243f66))
* **store:** move a saved Markdown file with its note ([#4057](https://github.com/substrate-systems/evermatter/issues/4057)) ([9714f06](https://github.com/substrate-systems/evermatter/commit/9714f068e85d4f2d42a05b52cc1ef6bcc0acd794))
* **upload:** finish the Cloud upload review follow-ups ([#4103](https://github.com/substrate-systems/evermatter/issues/4103)) ([c36478b](https://github.com/substrate-systems/evermatter/commit/c36478bf3eb5fb78449b6264c90920deb44e239d))
* **vault:** publish a moved Markdown original under exact governance ([#4111](https://github.com/substrate-systems/evermatter/issues/4111)) ([154dc6f](https://github.com/substrate-systems/evermatter/commit/154dc6f813747fb6ad029abf46178d9fe7209d14))
* **writes:** save profile-page notes after a reviewed preview ([#4091](https://github.com/substrate-systems/evermatter/issues/4091)) ([c03f3c5](https://github.com/substrate-systems/evermatter/commit/c03f3c52cb8d0fc46abcf6023e65bdf30139cea2))


## [0.242.0](https://github.com/substrate-systems/evermatter/compare/v0.241.0...v0.242.0) (2026-12-13)


### What's new

- **Files moved to another disk now open**

  Opening an original that was moved to another disk\, or one named without its top folder\, now works instead of saying it is unavailable\, even when bringing it back takes a while\.

- **Your assistant can read photos up close**

  Your assistant can now see a stored photo or scan at full detail\, piece by piece\, and turn a sideways page\, so it can read small print instead of guessing\.

- **Recordings show the moment you ask about**

  Asking about something said in a recording now brings back that moment\'s lines\, with the recording\'s name and time\, next to the note about it\.

- **An old failed save leaves the save notice**

  A save that failed over a week ago is no longer counted in the reply notice\. Nothing is deleted\: it stays in review until it lands\, is replaced or you dismiss it\.

- **First rows save with their new collection**

  When your records live in a database\, the first row you add as you create a collection now saves with it\, so you need not add that row again while the collection is set up\.

- **Saves continue while a collection is made**

  You can keep saving to other collections while Evermatter finishes setting up a new one in the background\.

- **Video pictures match their moment**

  Pictures kept from your new videos now show what was on screen at the time they name\, instead of sometimes showing the slide before\.

- **An unsure link save says so**

  When Evermatter cannot tell whether a link was saved\, your assistant now says that it is not confirmed\. Before\, it could say that the link was not saved\.

- **A saved page stays in its reply when edited**

  A save\'s reply no longer loses the page it just saved when another task rewrites that page at the same moment\, so the reply still names the page and its link\.

- **The memory health check passes again**

  The background check that confirms your memory still answers could report a failure after the rename even when the answer was right\. It now accepts the new and the old link spelling\.

- **Failed uploads give one plain reason**

  When a file could not be sent\, the reply now gives one plain reason\, and a refused upload tells the agent how to recover from a used upload\.


### Features

* **cloud:** resume large saves on Cloud cells that serve upload sessions ([#4088](https://github.com/substrate-systems/evermatter/issues/4088)) ([633c223](https://github.com/substrate-systems/evermatter/commit/633c22327f07d11f4a7247d2019829dcb004e29d))
* **media:** read an original image exactly: tiles, rotation, client limits and stale-list notice ([#4097](https://github.com/substrate-systems/evermatter/issues/4097)) ([ca6acfa](https://github.com/substrate-systems/evermatter/commit/ca6acfa676e3fda3da264ea3a67c1317b187d7ed))


### Bug Fixes

* **canary:** match a case's pinned ref in either scheme ([#4085](https://github.com/substrate-systems/evermatter/issues/4085)) ([b219dd0](https://github.com/substrate-systems/evermatter/commit/b219dd0d7cd0d392b3bf96acdbfb34cd4e86b21f))
* **egress:** keep a saved page in its reply when a rewrite replaces its name mid-read ([#4080](https://github.com/substrate-systems/evermatter/issues/4080)) ([0236bee](https://github.com/substrate-systems/evermatter/commit/0236beef2bc3b6cefea645ec2c707689c1f08592))
* **link-acquisition:** never call an unconfirmed link save "Not saved" ([#4079](https://github.com/substrate-systems/evermatter/issues/4079)) ([6437b0e](https://github.com/substrate-systems/evermatter/commit/6437b0e8027b9e77e307c2515bd62d27ada6bebf))
* **originals:** deliver an evicted original whose fetch outlasted the request deadline ([#4090](https://github.com/substrate-systems/evermatter/issues/4090)) ([5d773c4](https://github.com/substrate-systems/evermatter/commit/5d773c4a4848fd374c7ee70c6701a87f78dddb61))
* **recall:** name pages in the current scheme in a recall reply ([#4098](https://github.com/substrate-systems/evermatter/issues/4098)) ([8d02355](https://github.com/substrate-systems/evermatter/commit/8d02355ee72b9e59d2cd4209926e3dcf12d353ba))
* **recall:** show a cited recording's moment beside its note, whatever its rank ([#4096](https://github.com/substrate-systems/evermatter/issues/4096)) ([c22a207](https://github.com/substrate-systems/evermatter/commit/c22a2072a29aa931c0a2f3be220c42c614f41ad0))
* **saves:** follow-ups of the one-step upload and saves-contract batches ([#4075](https://github.com/substrate-systems/evermatter/issues/4075)) ([a87719c](https://github.com/substrate-systems/evermatter/commit/a87719ce3bd123a724c81b33ca68248f20db559f))
* **saves:** stop announcing a failed save a week after it failed; re-read a page the swap check finds replaced ([#4092](https://github.com/substrate-systems/evermatter/issues/4092)) ([dcc1dfe](https://github.com/substrate-systems/evermatter/commit/dcc1dfe8d4affb0053634a2ae13f2c58093ea797))
* **settings:** name a too-long whole number in the config instead of Python's hint ([#4086](https://github.com/substrate-systems/evermatter/issues/4086)) ([44074b9](https://github.com/substrate-systems/evermatter/commit/44074b99a3a89ee7a774890706f959c5bd8bcc04))
* **store:** save the first row with a new collection and finish setup in the background ([#4064](https://github.com/substrate-systems/evermatter/issues/4064)) ([7cc9678](https://github.com/substrate-systems/evermatter/commit/7cc9678a3b11ec198a902378bc8f2e64fa09743f))
* **video:** keyframes show the time they name, and detection thresholds are configuration ([#4087](https://github.com/substrate-systems/evermatter/issues/4087)) ([9179fcd](https://github.com/substrate-systems/evermatter/commit/9179fcd16fe42caf79567146eb538d5c28e47d92))


## [0.241.0](https://github.com/substrate-systems/evermatter/compare/v0.240.0...v0.241.0) (2026-12-13)


### What's new

- **A request to follow your skills on every turn**

  Setup now offers a short request asking your assistant to open your skills when they fit\, also later in a chat\. The guides show it for ChatGPT and claude\.ai\.

- **A hint when a saved skill grows long**

  Checking your notes now tells you when a saved skill has grown too long to read in full on every use\, and a new guide explains how to split it into parts\.

- **Clearer replies when a save cannot finish**

  A same\-named file gets a free name\, a part\-way save keeps the files it left out\, a reused upload handle names the save holding the file\, and a busy read says whose save it waited for\.

- **Questions across collections**

  On supported personal Linux installs\, your assistant can now match entries across collections and rank them within groups using only the information you let it see\.

- **Saved links are never called failed**

  When a link was saved while Evermatter was busy\, your assistant could tell you that it failed\. It now says that the link is saved\.

- **Slow link saves answer at once**

  When a link takes a while to download\, your assistant now answers you at once and checks the save when you next ask\.

- **Assistants say what they could not see**

  When you ask about a video or recording\, your assistant checks what Evermatter holds first and says plainly which parts\, such as the picture or the sound\, it could not reach\.

- **Zoom into large photos at full detail**

  Asking to see part of a very large photo now shows that part at the photo\'s own resolution\, where before it was refused as too large\.

- **Long recaps save in full**

  Long session recaps now save in full\.

- **Messages in your name use your memory**

  Your assistant now checks your memory before it writes a message in your name\, even a short text\, so it can write the way you do and knows who it is for\.

- **Less waiting after a change**

  When many items need review\, changing how Evermatter works takes less time and lets other saves go through sooner\.

- **Your records overview**

  When you ask about one collection\, Evermatter checks only that collection’s observations for records you may have missed\.

- **Saves go through while memory catches up**

  After a restart\, Evermatter can take new saves between batches of earlier changes that still need indexing\.

- **Later changes reach your pages again**

  A page Evermatter wrote is no longer mistaken for your own edit\, so later changes to it reach the file again\.

- **Retried saves go through while others save**

  Retrying a kept save now goes through while other changes are being saved and shows the saved page\, and a refused retry offers itself again with your changes\.

- **Unreachable collections stay in your list**

  Your list of collections now names a collection that Evermatter cannot reach at the moment\, instead of leaving it out without a word\.

- **Self\-hosted vaults now live on one computer**

  If you run Evermatter on your own computers\, each vault now lives on one of them and the others reach it through its connector\; a vault set up across computers stops with steps to fix it\.

- **Keep a disk file in one step**

  If you run Evermatter yourself\, your assistant can now keep a file from its own disk in one step\: it runs one short command\, instead of several round trips\.

- **A repeated upload reports it may have saved**

  Running the same upload command again now says the file may already be saved and how to check\, instead of wrongly saying it can no longer be used\.

- **Your involvement choice gets through**

  When Evermatter takes too long to load your context\, your coding assistant can pick up how involved you want it to be on a later message\.


### ⚠ BREAKING CHANGES

* **lease:** one machine owns each vault; refuse a writer lease across machines ([#4031](https://github.com/substrate-systems/evermatter/issues/4031))

### Features

* **cloud:** start an identity rewrite from the serving cell ([#4049](https://github.com/substrate-systems/evermatter/issues/4049)) ([aeb2bd8](https://github.com/substrate-systems/evermatter/commit/aeb2bd8fea04301793e75b8579a20c289e110c53))
* **lease:** one machine owns each vault; refuse a writer lease across machines ([#4031](https://github.com/substrate-systems/evermatter/issues/4031)) ([2d481aa](https://github.com/substrate-systems/evermatter/commit/2d481aa6ed4aa069ebd6574461f27cb05dc02e5d))
* **lexical:** time a ranked lexical query in six stages and measure them under contention ([#4044](https://github.com/substrate-systems/evermatter/issues/4044)) ([4080bde](https://github.com/substrate-systems/evermatter/commit/4080bde0202de22c83d26e51e3e6d31c2b35ddb8))
* **records:** enable governed SQL on supported personal Linux installs ([#4062](https://github.com/substrate-systems/evermatter/issues/4062)) ([5cdb1f4](https://github.com/substrate-systems/evermatter/commit/5cdb1f4a229f7790d17ae469e3339205b49ef1a2))
* **skills:** ask for listed skills on every turn, and replay a chat client that sees only the server ([#4068](https://github.com/substrate-systems/evermatter/issues/4068)) ([18a0491](https://github.com/substrate-systems/evermatter/commit/18a04912cee19c5d56e87f59cdf3d18985f05daf))
* **skills:** assistants check what is held and name what they could not reach ([#4069](https://github.com/substrate-systems/evermatter/issues/4069)) ([5bf4aad](https://github.com/substrate-systems/evermatter/commit/5bf4aadd30d928b694ce682ca02116833c13a47f))
* **skills:** recall before drafting a message in the user's name ([#3772](https://github.com/substrate-systems/evermatter/issues/3772)) ([3f3ee61](https://github.com/substrate-systems/evermatter/commit/3f3ee61452f3c301d07c407915817e5b34342144))
* **upload:** keep a file from the agent's disk in one step ([#3948](https://github.com/substrate-systems/evermatter/issues/3948)) ([19ae5b3](https://github.com/substrate-systems/evermatter/commit/19ae5b377c1aca0201ef5ec843c46a3d70dbfc39))


### Bug Fixes

* **fixity:** drop a kept-copy entry whose copy is gone, and report an offer ready once its copy is in place ([#3789](https://github.com/substrate-systems/evermatter/issues/3789)) ([2755328](https://github.com/substrate-systems/evermatter/commit/2755328a028c8a46602fd79c0b64a5ec09a83263))
* **hooks:** recover saved involvement after a slow context request ([#4055](https://github.com/substrate-systems/evermatter/issues/4055)) ([0766b19](https://github.com/substrate-systems/evermatter/commit/0766b194ae47bd5b41a1151e6a52e0b02789485d))
* **images:** show a region of a large original at the original resolution ([#4066](https://github.com/substrate-systems/evermatter/issues/4066)) ([c897172](https://github.com/substrate-systems/evermatter/commit/c89717290fc46e3929bc8bb1eec19883d2587fe4))
* **link-acquisition:** answer the person while a slow link still downloads ([#4071](https://github.com/substrate-systems/evermatter/issues/4071)) ([ece1b7a](https://github.com/substrate-systems/evermatter/commit/ece1b7a9ce23a293b6d43a2559461cb577b696a0))
* **link-acquisition:** never call a saved link a failed save ([#4073](https://github.com/substrate-systems/evermatter/issues/4073)) ([6ccb0dd](https://github.com/substrate-systems/evermatter/commit/6ccb0dd26ff753a463566e063a54a4167526c173))
* **records:** keep a large store vault answering within its allowance ([#4043](https://github.com/substrate-systems/evermatter/issues/4043)) ([cea4b67](https://github.com/substrate-systems/evermatter/commit/cea4b6774404bc1bb712cf0d51ec42145675ffde))
* **saves:** keep and name what a refused or part-way save left out ([#4077](https://github.com/substrate-systems/evermatter/issues/4077)) ([b22ee28](https://github.com/substrate-systems/evermatter/commit/b22ee283b66c193d7405be384849e1fb4b2e6ccb))
* **saves:** land every valid save, or refuse it at the call with the exact fix ([#4052](https://github.com/substrate-systems/evermatter/issues/4052)) ([61b1acf](https://github.com/substrate-systems/evermatter/commit/61b1acf13121e35265e7500547381922e6975093))
* **store:** recognise Evermatter's own projection, commit redeemed saves beside other writes, and list unreachable collections ([#4029](https://github.com/substrate-systems/evermatter/issues/4029)) ([3a9b224](https://github.com/substrate-systems/evermatter/commit/3a9b224b4ecaa87b38c757a352681bce92f3368b))
* **tests:** stop the link tests failing at random on a busy runner ([#4072](https://github.com/substrate-systems/evermatter/issues/4072)) ([b3e8ac8](https://github.com/substrate-systems/evermatter/commit/b3e8ac818a5178ae0c733ebf07cb8ca9d8e33c97))


## [0.240.0](https://github.com/substrate-systems/evermatter/compare/v0.239.0...v0.240.0) (2026-12-12)


### What's new

- **Your assistant sees what is on your day**

  When your plans are kept inside Evermatter\, not as files in your folder\, your assistant now starts from what is due today\, waiting\, overdue or coming this week\, in the time zone you set\.


### Features

* **agenda:** carry the owner's dated agenda in recall ([#4016](https://github.com/substrate-systems/evermatter/issues/4016)) ([59801f5](https://github.com/substrate-systems/evermatter/commit/59801f51d2abef3eecdde34375d38dd469e595a4))


## [0.239.0](https://github.com/substrate-systems/evermatter/compare/v0.238.0...v0.239.0) (2026-12-12)


### What's new

- **Recordings show beside their notes**

  When a note you saved from a recording leaves out the moment you ask about\, your assistant now finds the recording\'s own words with that note\, and the time they were said\.


### Features

* **chart:** choose which Cloud MCP hostname discovery offers first ([#4045](https://github.com/substrate-systems/evermatter/issues/4045)) ([f67d377](https://github.com/substrate-systems/evermatter/commit/f67d377957fcbae5b7c81189989a5049ab6dff04))
* **recall:** reach a recording's passage through the note that cites it ([#4040](https://github.com/substrate-systems/evermatter/issues/4040)) ([53a60ca](https://github.com/substrate-systems/evermatter/commit/53a60ca74475ccf5feea0fd29857bdcf3bf33e5d))


### Bug Fixes

* **merge-queue:** read the queue status by name ([#4053](https://github.com/substrate-systems/evermatter/issues/4053)) ([b1254dd](https://github.com/substrate-systems/evermatter/commit/b1254dd6f2d5aa8c17045ffb2461116b04642b89))


## [0.238.0](https://github.com/substrate-systems/evermatter/compare/v0.237.0...v0.238.0) (2026-12-12)


### What's new

- **Reminders follow your saved level**

  Your assistant\'s reminders on your computer now follow the involvement level you saved in Evermatter\, instead of a separate setting on that computer\.


### Features

* **bench:** write an eval-runs record draft beside each outcome report ([#4041](https://github.com/substrate-systems/evermatter/issues/4041)) ([5b42b74](https://github.com/substrate-systems/evermatter/commit/5b42b7403f8099f375d5dab9a187fe32b7ec71c8))
* **prominence:** run the client hooks at the saved involvement level ([#4042](https://github.com/substrate-systems/evermatter/issues/4042)) ([ea24f02](https://github.com/substrate-systems/evermatter/commit/ea24f02c9cc1f079bfce6747512b09385f981f5f))


## [0.237.0](https://github.com/substrate-systems/evermatter/compare/v0.236.0...v0.237.0) (2026-12-12)


### What's new

- **One unusual word can find your note**

  When one word in your message is unusual\, your assistant now finds the note that says it in the same sentence as another word you used\, instead of coming back empty\.

- **Merging look\-alike folders finishes**

  Merging two folders whose names differ only in capital letters now moves every file\, including files in subfolders that only one of them had\, instead of skipping most of them\.

- **Keep a video you hold with its link**

  Your assistant can now keep a video you already have together with its link and the post\'s comments\, and saving a short video from a link no longer fails\.

- **Updates install the tested versions**

  After an update\, your Evermatter runs the exact library versions that release was tested with\, so an update no longer pulls in untested newer ones\.

- **Searches keep working during saves**

  Searching your memory no longer fails with a busy message while another save is under way\.

- **Run setup after a storage upgrade**

  After your vault moves to the new storage format\, you can run setup again to refresh its guidance and save your pack choices\.


### Features

* **link-capture:** keep a video you already hold with its link and comments ([#3795](https://github.com/substrate-systems/evermatter/issues/3795)) ([2331c33](https://github.com/substrate-systems/evermatter/commit/2331c33397713bc7df8709da50416895f05ea383))
* **query:** run a caller's SQL statement in a worker process under a wall-clock kill ([#4023](https://github.com/substrate-systems/evermatter/issues/4023)) ([107d3db](https://github.com/substrate-systems/evermatter/commit/107d3db33428438120a18e91cd47e3183050934a))


### Bug Fixes

* **governance:** read the governance store without its identity domain ([#4026](https://github.com/substrate-systems/evermatter/issues/4026)) ([192e38c](https://github.com/substrate-systems/evermatter/commit/192e38cdeea7ee6ea7ab567db1b3aa661eda4482))
* **merge-queue:** test a head only when auto-merge was enabled after it appeared ([#4037](https://github.com/substrate-systems/evermatter/issues/4037)) ([14ff9cb](https://github.com/substrate-systems/evermatter/commit/14ff9cb34f313e8e4f23fb17c04f66a73d0441fa))
* **recall:** lead to the page that holds a turn's one distinctive word beside another turn word ([#4024](https://github.com/substrate-systems/evermatter/issues/4024)) ([7e804cb](https://github.com/substrate-systems/evermatter/commit/7e804cbfef589f495c72aa4113104e59ad81fa93))
* **store:** let a folder merge move subfolders that only one spelling holds ([#4036](https://github.com/substrate-systems/evermatter/issues/4036)) ([c518bf6](https://github.com/substrate-systems/evermatter/commit/c518bf6c7c548e2a02fdca7067898a0c8fd211f0))
* **store:** run setup and scaffold updates on migrated vaults ([#3998](https://github.com/substrate-systems/evermatter/issues/3998)) ([51b217e](https://github.com/substrate-systems/evermatter/commit/51b217eba36f6a3c053393e6ff885e3c41379b49))
* **upgrade:** install each release's locked dependency set when staging ([#4030](https://github.com/substrate-systems/evermatter/issues/4030)) ([6b7c58f](https://github.com/substrate-systems/evermatter/commit/6b7c58f6197407659db55f1094d7e7e2e53672b5))


## [0.236.0](https://github.com/substrate-systems/evermatter/compare/v0.235.1...v0.236.0) (2026-12-11)


### What's new

- **First rows of new collections are not lost**

  When a new collection is still being set up\, its first row is no longer dropped while the save reports success\; your assistant is told it was not saved and can add it again\.

- **New collections finish after a slow copy**

  When a copy stalls while a collection is created\, reading keeps working\, saving resumes on its own once the collection is ready\, and leftover empty copies clear on their own\.

- **Exports carry your latest collection changes**

  Exporting your vault now includes every collection change you have saved\, and it stops instead of making a copy that cannot be restored\.

- **Your goals say which project they came from**

  Goals that come from the project you are working in now say which project they belong to\, and still arrive when the topic match could not run\, with a note that the topics were not checked\.


### Features

* **store:** export the collection member from a live-store snapshot ([#4011](https://github.com/substrate-systems/evermatter/issues/4011)) ([f297996](https://github.com/substrate-systems/evermatter/commit/f297996c878294c7b7bb73bdef82248756ca3d9d))


### Bug Fixes

* **links:** read People/Name and people/Name as paths, not titles ([#4010](https://github.com/substrate-systems/evermatter/issues/4010)) ([3c55d87](https://github.com/substrate-systems/evermatter/commit/3c55d8749c5c345ab1508b76a407ed0cbe5c6207))
* **profiles:** name the project behind served goals and keep them when selection cannot run ([#4015](https://github.com/substrate-systems/evermatter/issues/4015)) ([d6bda2f](https://github.com/substrate-systems/evermatter/commit/d6bda2fe97d0fd2d14a9ccf795e1ad63e809669c))
* **store:** keep a store vault serving while a collection create waits, and never lose its first row ([#4017](https://github.com/substrate-systems/evermatter/issues/4017)) ([2927547](https://github.com/substrate-systems/evermatter/commit/292754778d157ee53271ac7d37df44fd3342c116))


## [0.235.1](https://github.com/substrate-systems/evermatter/compare/v0.235.0...v0.235.1) (2026-12-11)


### What's new

- **The installer says Evermatter**

  The install and upgrade scripts now call the product Evermatter and start it with the evermatter command\, and your background service shows the Evermatter name\.

- **Upgrades survive a busy machine**

  A service upgrade no longer fails when your computer is busy while it checks the new release\, and if the check does run out of time the message now says that it timed out\.


### Bug Fixes

* **upgrade:** give the replacement probes room on a busy machine and report a timeout as one ([#4008](https://github.com/substrate-systems/evermatter/issues/4008)) ([a45e9fa](https://github.com/substrate-systems/evermatter/commit/a45e9fa5d58d92205661381275f79ee89a19a35a))


## [0.235.0](https://github.com/substrate-systems/evermatter/compare/v0.234.2...v0.235.0) (2026-12-11)


### What's new

- **Assistants told to make a page for a new contact**

  When you tell an assistant about someone new\, it is now told to link each person and company you mention\, and to make a page for the one you are telling it about\.

- **Links to titles with a slash work**

  Linking a new page to an existing page whose title contains a slash now finds that page\, instead of leaving a broken link\.

- **Shared records hide nested private links**

  Someone you share records with no longer sees a link to a page they cannot open when that link sits inside a grouped field of a record\.

- **Project binding finds your vault**

  Binding a repository to a project from the command line now finds your vault from your settings\, instead of asking for the vault path every time\.

- **A self\-hosted server shows the Evermatter logo**

  The connector icon and the browser tab icon of a self\-hosted Evermatter server now show the Evermatter logo\.

- **Less work while your vault is idle**

  Evermatter does less background file work when your vault has no changes waiting\.

- **Unconfirmed saves can finish**

  When a save could not be confirmed\, your assistant can now check it and send it again or mark it saved\, and it asks you first when the page may have changed since\.

- **Evermatter works in Gemini and Antigravity**

  You can now add Evermatter to Gemini CLI as an extension\, and to Google Antigravity by adding its address\, then sign in to your Evermatter account\.

- **Full\-width characters in note names work**

  You can edit and browse notes whose names contain full\-width brackets or decomposed accents\.

- **Claude plugin listing says Evermatter**

  In Claude Code\, Evermatter\'s plugin marketplace and install name now say evermatter\; a plugin added under the old name keeps working and updates the same way\.

- **Evermatter names its own command**

  The command line\, its help and its messages now say Evermatter\, and the older command names still work\.

- **Messages and docs say Evermatter**

  Startup messages\, help text\, error messages\, the guides and the entries Evermatter writes into your vault now call the product Evermatter instead of its old name\.

- **Usage counts carry the Evermatter name**

  The usage and speed counts that Evermatter reports for monitoring now start with evermatter\_ instead of exomem\_\, and the counts kept so far carry over\.

- **Indexing follows your changes**

  When your vault uses the new store\, Evermatter updates its link index one changed page at a time\.


### Features

* install Evermatter Cloud from Gemini CLI and add it to Antigravity ([#3797](https://github.com/substrate-systems/evermatter/issues/3797)) ([725ab5f](https://github.com/substrate-systems/evermatter/commit/725ab5f40d2bbef4c2df9c48022ad98a616ea0e9))
* **metrics:** serve product and executor metrics under evermatter_ names ([#3922](https://github.com/substrate-systems/evermatter/issues/3922)) ([dce8c80](https://github.com/substrate-systems/evermatter/commit/dce8c802770761abc3d61d4108d0704bd807e6aa))
* **query:** answer read-only SQL across the collections an agent may read ([#3938](https://github.com/substrate-systems/evermatter/issues/3938)) ([e695972](https://github.com/substrate-systems/evermatter/commit/e695972035c1c430ebcb7aaf6e1a26c9c3626934))


### Bug Fixes

* **capture:** resolve slashed titles and teach linking a new contact ([#3740](https://github.com/substrate-systems/evermatter/issues/3740)) ([fa57332](https://github.com/substrate-systems/evermatter/commit/fa573322515f32fc1f4a80080e7f690503a7592e))
* keep store-mode indexing incremental ([#3985](https://github.com/substrate-systems/evermatter/issues/3985)) ([f823774](https://github.com/substrate-systems/evermatter/commit/f823774ae8ad83cbd818a2cbacaa91ca6de91c5b))
* **merge-queue:** read every page of a head's checks so the queue sees its own status ([#3999](https://github.com/substrate-systems/evermatter/issues/3999)) ([263cbc5](https://github.com/substrate-systems/evermatter/commit/263cbc56d3b78fe0d438ba28e5989edc98f85577))
* **names:** edit and list notes with full-width or macOS-spelled names ([#3743](https://github.com/substrate-systems/evermatter/issues/3743)) ([faa5e64](https://github.com/substrate-systems/evermatter/commit/faa5e64ff8de74d5c992e9b12ddcad5ed3fddd4d))
* **plugins:** show Evermatter everywhere in the directory packages and fit the directory limits ([#3829](https://github.com/substrate-systems/evermatter/issues/3829)) ([155ddb8](https://github.com/substrate-systems/evermatter/commit/155ddb8f4c7ff1d13affb79ae038dbf154a8fdc9))
* **query:** bound the compiled size of a caller's SQL statement ([#4009](https://github.com/substrate-systems/evermatter/issues/4009)) ([f457d85](https://github.com/substrate-systems/evermatter/commit/f457d855451c2e66d7bb9d384d1dfb409e06f0ac))
* **saves:** settle unconfirmed saves after checking what landed ([#3993](https://github.com/substrate-systems/evermatter/issues/3993)) ([984297a](https://github.com/substrate-systems/evermatter/commit/984297a5a25634a73aedd3e044629554243735ed))
* **settings:** emit EVERMATTER_ setting names everywhere and let project bind find the vault ([#4001](https://github.com/substrate-systems/evermatter/issues/4001)) ([0fb56dc](https://github.com/substrate-systems/evermatter/commit/0fb56dc7ba0c70a2c27f9b5b147b7c0eeeae3649))
* **store:** measure backup growth before pruning and cut idle work ([#3997](https://github.com/substrate-systems/evermatter/issues/3997)) ([42a5212](https://github.com/substrate-systems/evermatter/commit/42a521254b1fbce0e1ee9e99a70ec0656a3b6447))


## [0.234.2](https://github.com/substrate-systems/evermatter/compare/v0.234.1...v0.234.2) (2026-12-10)


### What's new

- **Shared lists keep linked pages**

  When someone can read a page you shared\, its entry stays in recent lists even if the link uses only the last part of the path\.


### Bug Fixes

* **store:** keep a restricted listing's item linked by a partial path ([#3943](https://github.com/substrate-systems/evermatter/issues/3943)) ([331e3cd](https://github.com/substrate-systems/evermatter/commit/331e3cda1710476da9f36040386517208477abe3))


## [0.234.1](https://github.com/substrate-systems/evermatter/compare/v0.234.0...v0.234.1) (2026-12-10)


### What's new

- **Saves are quicker**

  Saving to your memory takes less time\, and the record of past saves is now trimmed as it grows\, so a long history no longer keeps slowing each save down\.

- **Vaults your assistant wrote move to the store**

  A vault whose pages your assistant wrote can now move to store mode\, after one repair that the move asks for if an earlier version wrote them\.

- **Collection errors point to the connection**

  When your assistant cannot find a collection you used before\, Evermatter tells it to check which vault is connected\.

- **Requests during reference repair**

  Evermatter gives active requests a turn while it repairs its page reference lookup in the background\.

- **Recall keeps found pages at a late time cut**

  When time runs out after recall has read the pages it found\, it now still gives you those pages instead of an empty answer\.

- **Faster saves after background work**

  Routine background work no longer makes the next save recheck all your records\.

- **A late save says its advice is unavailable**

  A save that runs out of time now returns what it stored and says its follow\-up suggestions are unavailable\, instead of making you wait for them\.


### Bug Fixes

* **budget:** stop a committed save's advice at the call's deadline ([#3974](https://github.com/substrate-systems/evermatter/issues/3974)) ([5c19ee3](https://github.com/substrate-systems/evermatter/commit/5c19ee3b66e225b6d194651fea0a79a46fc61f12))
* explain when a collection is unavailable ([#3984](https://github.com/substrate-systems/evermatter/issues/3984)) ([16d351f](https://github.com/substrate-systems/evermatter/commit/16d351f5977b78ba26b6c434af3773ad5d4c75a0))
* **intake:** word the turn notes for every surface ([#3849](https://github.com/substrate-systems/evermatter/issues/3849)) ([4cbc7b1](https://github.com/substrate-systems/evermatter/commit/4cbc7b1971cdc2e0d2a358834812da0224894d5c))
* **recall:** give active requests a turn during reference repair ([#3982](https://github.com/substrate-systems/evermatter/issues/3982)) ([c3ab5cf](https://github.com/substrate-systems/evermatter/commit/c3ab5cf7cd2fa086a554db0384494970e6bd46ac))
* **recall:** keep found pages when a later step times out ([#3979](https://github.com/substrate-systems/evermatter/issues/3979)) ([e3c553e](https://github.com/substrate-systems/evermatter/commit/e3c553e934b5a5561fbeb4a41a8a9b7ae152b680))
* **store:** avoid rechecking records after routine upkeep ([#3978](https://github.com/substrate-systems/evermatter/issues/3978)) ([b196370](https://github.com/substrate-systems/evermatter/commit/b19637016100f0adf3cd3acea9ef71a8150bee9c))
* **store:** let tool-written vaults migrate and keep owner counts in store mode ([#3957](https://github.com/substrate-systems/evermatter/issues/3957)) ([2f32f29](https://github.com/substrate-systems/evermatter/commit/2f32f299de5e3347611c7a427e4cd222e50ba261))


### Performance

* **saves:** answer faster when the activity log is long ([#3750](https://github.com/substrate-systems/evermatter/issues/3750)) ([bcbdc73](https://github.com/substrate-systems/evermatter/commit/bcbdc7313595ac68a8119412830ee39c9619cf63))


## [0.234.0](https://github.com/substrate-systems/evermatter/compare/v0.233.0...v0.234.0) (2026-12-10)


### What's new

- **Deleted record pages are noticed**

  If you delete a record\'s page\, Evermatter now holds the deletion for you to confirm\, instead of sometimes never noticing it\.

- **A slow memory service delays fewer replies**

  When your memory service is slow to answer\, your assistant stops waiting on it for a few minutes\, so most replies no longer pause first\.

- **Recall keeps pages it found**

  When time runs short\, recall keeps the relevant pages it has already found instead of dropping them all\.

- **Skills with dates load in Claude Code**

  A saved skill whose details include a date or time now loads when Claude Code picks it\, instead of being refused as not matching\.

- **A save that changed nothing says try again**

  When a save that changed nothing cannot confirm its result in time\, your memory now says to try again\, instead of saying it does not know whether the save went through\.

- **Cloud names the image to download**

  When an image cannot be shown on Cloud\, the message now names the exact file to download\.

- **Fewer saves end unconfirmed**

  More saves that landed now say so\, and a save that was turned down says why and keeps your text\, instead of being left as not confirmed or saved twice\.

- **Lists with links to pages open quickly**

  Asking your assistant to show a list whose entries link to your pages now answers right away\, instead of stopping because it took too long\.

- **Saves keep working as a full check starts**

  When your memory starts a full check of your pages\, your saves no longer wait while the check rebuilds its list of links between pages\.

- **Save a link by its address**

  Give your assistant a web page\, a PDF or an audio file by its address and it is saved for you\, with its text where the site allows\. You no longer need to paste it\.

- **Source previews finish warming up**

  Previewing a new type for a saved source right after a move now gets its links ready in the background\, instead of sometimes saying it is still warming up without making progress\.

- **Export advice works in Git Bash**

  On Windows\, a command that Evermatter suggests after an export problem now keeps an ordinary folder on your own drives intact when you paste it into Git Bash\, instead of saving to a different folder\.

- **Save files of several gigabytes**

  Your assistant can now save a recording or other file of up to 10 GB to your own server\. It sends a large file in parts\, so a dropped connection does not start it over\.

- **Why a skill does not load**

  Checking your notes now shows which skills a scanned connector\, such as a Directory connector on claude\.ai\, refuses for size or file kind\, and that they still work in the vault\.


### Features

* **cloud:** let Cloud cells move to store mode inside an upgrade hold ([#3955](https://github.com/substrate-systems/evermatter/issues/3955)) ([44de22a](https://github.com/substrate-systems/evermatter/commit/44de22ad1f6982a70c0b94f3a24731c7e9251278))
* **cloud:** send files larger than 100 MiB to Evermatter Cloud in parts ([#3924](https://github.com/substrate-systems/evermatter/issues/3924)) ([7a364cc](https://github.com/substrate-systems/evermatter/commit/7a364ccfbd5ce52c2ab0b3d7519387be1f9124d5))
* **link-acquisition:** save a page, PDF or audio file from its link ([#3859](https://github.com/substrate-systems/evermatter/issues/3859)) ([9e86fab](https://github.com/substrate-systems/evermatter/commit/9e86fab07a7c18e7b7cce732c27a6dbb829571b7))


### Bug Fixes

* **canary:** name the recall canary to the server so usage counts can leave its turns out ([#3965](https://github.com/substrate-systems/evermatter/issues/3965)) ([da99239](https://github.com/substrate-systems/evermatter/commit/da992393afcb3d1090829d4ff640e68b97dea725))
* **ci:** hold the merge queue on a red main and test its fix first ([#3843](https://github.com/substrate-systems/evermatter/issues/3843)) ([5f81584](https://github.com/substrate-systems/evermatter/commit/5f815842eadd8460e5ea62fa0d19dc7fc5190bdb))
* **cloud:** fail the canary scan when a scanned pod runs on another node ([#3960](https://github.com/substrate-systems/evermatter/issues/3960)) ([2c125ef](https://github.com/substrate-systems/evermatter/commit/2c125ef839353bf25422a17fd1b2ca7c3e832240))
* **cloud:** hold the runbook canary scan to the chart's guarded namespaces ([#3958](https://github.com/substrate-systems/evermatter/issues/3958)) ([5db98d0](https://github.com/substrate-systems/evermatter/commit/5db98d0b84f411a3b5b1ab3caf05f73ba14b0140))
* **cloud:** keep Cloud text out of export advice and cell id copies in step ([#3947](https://github.com/substrate-systems/evermatter/issues/3947)) ([9f02e01](https://github.com/substrate-systems/evermatter/commit/9f02e01eb4000111a9fe846e88d3fc0548487d50))
* **cloud:** quote Windows export advice for Git Bash and import the cell id format ([#3934](https://github.com/substrate-systems/evermatter/issues/3934)) ([07e23c2](https://github.com/substrate-systems/evermatter/commit/07e23c2f480d687002170de692dce5780c6726a6))
* **cloud:** relay account notices to assistants and settle the lock wait and access-log contract ([#3975](https://github.com/substrate-systems/evermatter/issues/3975)) ([8dd85c5](https://github.com/substrate-systems/evermatter/commit/8dd85c566d3db90b9d9a7ec7e5d546e653b13925))
* **cloud:** scan new-prefix cell namespaces for canaries ([#3951](https://github.com/substrate-systems/evermatter/issues/3951)) ([cdee783](https://github.com/substrate-systems/evermatter/commit/cdee783ee6904229c242a163cb63edea4afd2904))
* **collections:** hold a record page deletion seen before the view census completes ([#3969](https://github.com/substrate-systems/evermatter/issues/3969)) ([afb4a6d](https://github.com/substrate-systems/evermatter/commit/afb4a6d290f36b820bdb0c58a8232c8007c02e96))
* follow-ups to link saving, download links and image views on Cloud ([#3950](https://github.com/substrate-systems/evermatter/issues/3950)) ([f7b8977](https://github.com/substrate-systems/evermatter/commit/f7b89772658782ef1637f58afd7356a0fefd75fe))
* **hooks:** back off a session-context fetch that keeps timing out ([#3968](https://github.com/substrate-systems/evermatter/issues/3968)) ([e419a61](https://github.com/substrate-systems/evermatter/commit/e419a6120a7536433a2574d829a0fdc836bac3e2))
* **intake:** end every save with the outcome Evermatter already knows ([#3932](https://github.com/substrate-systems/evermatter/issues/3932)) ([c8167f9](https://github.com/substrate-systems/evermatter/commit/c8167f9bcbfbb059f2cc4d2e5cfc9186fd39daef))
* let held saves give up on time and steady busy preview reads ([#3949](https://github.com/substrate-systems/evermatter/issues/3949)) ([6ee6d31](https://github.com/substrate-systems/evermatter/commit/6ee6d317d39e55b333610787d986b2dac5709d65))
* **recall:** keep the leads recall found when time runs short ([#3891](https://github.com/substrate-systems/evermatter/issues/3891)) ([d6426eb](https://github.com/substrate-systems/evermatter/commit/d6426eb6ab21fb61553400dff9757806caf50167))
* **reclassify:** start a cold preview's link build on a busy registry and steady four shard tests ([#3941](https://github.com/substrate-systems/evermatter/issues/3941)) ([edad355](https://github.com/substrate-systems/evermatter/commit/edad3559820c889bd51ca5ea7f01868b49403306))
* **rehearsal:** measure each phase with its search lanes warm and count every answer difference ([#3973](https://github.com/substrate-systems/evermatter/issues/3973)) ([889e00b](https://github.com/substrate-systems/evermatter/commit/889e00b90a3ce3630d1c155817ac5d7ed2b00909))
* **skills:** report the client limits a scanned connector sets and tidy the skills batch ([#3933](https://github.com/substrate-systems/evermatter/issues/3933)) ([caeda4f](https://github.com/substrate-systems/evermatter/commit/caeda4f7d7c5f9f8d10c26b6256a97bb6c23184b))
* **skills:** serve skill front matter that every YAML reader reads as listed ([#3964](https://github.com/substrate-systems/evermatter/issues/3964)) ([455e599](https://github.com/substrate-systems/evermatter/commit/455e59919443f74ea6f87c232d955339ad59e9bc))
* **store:** a save that changed nothing says retry when its reply is held ([#3959](https://github.com/substrate-systems/evermatter/issues/3959)) ([bac24ee](https://github.com/substrate-systems/evermatter/commit/bac24eeb3fe57bd65caee36774d5ceb1bdff81d8))
* **store:** close governance gate gaps and let the store-mode rehearsal run on a real vault copy ([#3954](https://github.com/substrate-systems/evermatter/issues/3954)) ([e59e61e](https://github.com/substrate-systems/evermatter/commit/e59e61e15ff4a0ee1665fd849140544781aec279))
* **store:** keep a restricted root-vault listing's links at their full path ([#3937](https://github.com/substrate-systems/evermatter/issues/3937)) ([d96e9f4](https://github.com/substrate-systems/evermatter/commit/d96e9f47ca8f2bdec9401ca32a4b932bfcaa59c6))
* **store:** saves keep working as a reconcile starts; linked lists open fast ([#3944](https://github.com/substrate-systems/evermatter/issues/3944)) ([ae0c786](https://github.com/substrate-systems/evermatter/commit/ae0c786d95098cce1c59734faa411f24ba7bc275))
* **uploads:** send files larger than one request in parts on every lane ([#3770](https://github.com/substrate-systems/evermatter/issues/3770)) ([4fcb0a2](https://github.com/substrate-systems/evermatter/commit/4fcb0a26ae941946a573e5d16b7209a82cba2571))


## [0.233.0](https://github.com/substrate-systems/evermatter/compare/v0.232.0...v0.233.0) (2026-12-09)


### What's new

- **Saves return their details when memory is busy**

  When your memory is busy with background work\, your assistant now gets the details of a page you just saved\, instead of only being told it was saved with its details held back\.

- **Slow reads say what they skipped**

  When a read runs out of time\, your assistant now sees which parts were skipped and reads again later\, instead of treating a partial answer as complete\.

- **Shared index pages show only shared pages**

  When you share part of your memory\, the index pages the other person reads now list only what you shared\, and none of the notes you wrote by hand on those pages\.

- **Stopping Evermatter finishes cleanly**

  Stopping Evermatter while it is still tidying up in the background now waits a moment and stops cleanly\, instead of saying the handoff is still pending\.

- **Seamless installs can take the new name**

  If you set up the service with seamless upgrades\, you can now move it to the Evermatter name on request\, and undo that move\, the same way as other installs\.

- **Saved skills can show up in more apps**

  Apps that support standard skills\, such as Claude\, can now list your saved skills and the files kept beside them\.

- **Memory loads faster with many collections**

  Your assistant now gets its memory ready faster at the start of a reply when you keep many collections\, because the access checks it already made are reused until something changes\.

- **Outside edits keep your spelling**

  Files changed in another editor now keep your exact spelling\, and Evermatter suggests the registered spelling for you to review\; exports also say what a fresh start cannot carry forward\.

- **Session recaps save with a stray link**

  When your assistant saves a recap of your session and links it to something that is not a page\, the recap now saves and the assistant is told which link it skipped\.

- **Hand\-edited entity rows are kept**

  A hand\-edited row on the Entities index page is now kept and given the current count instead of getting a second row beside it\.

- **Renaming a hidden page keeps its name hidden**

  When you rename a page that an app may not see\, pages that app can read keep their old link\, which still opens the renamed page\, so the app never learns the new name\.

- **Rankings from your collections are right**

  Asking your assistant for top items in a collection\, such as the things you logged most often\, now returns them in the right order\, and a new empty collection answers instead of failing\.

- **Big vaults use less memory after they open**

  A very large vault uses much less memory while it prepares search after it opens\.

- **Saved notes keep reaching your memory overview**

  Notes you save now keep appearing in your assistant\'s overview of your memory\, instead of stopping after the service quietly switches to a fresh copy of itself\.

- **Shared index pages hide folders**

  When you share part of your memory\, the index pages the other person reads no longer show the name or description of a folder whose pages you kept back\.

- **Export advice keeps odd folder names intact**

  On Windows\, a command that Evermatter suggests after an export problem now keeps a folder name with a dollar sign\, a backtick or an apostrophe intact when you paste it into PowerShell\.

- **File checks pause while recall answers**

  The regular check of your files now pauses while your assistant is reading your memory\, instead of competing with it for time\.


### Features

* **chart:** write EVERMATTER_ setting names from the chart and cellctl ([#3923](https://github.com/substrate-systems/evermatter/issues/3923)) ([7d046c8](https://github.com/substrate-systems/evermatter/commit/7d046c84decf304086d1ad22b2d58e72f704d2c3))
* **install:** let a seamless install move to the Evermatter names on request ([#3920](https://github.com/substrate-systems/evermatter/issues/3920)) ([c16435e](https://github.com/substrate-systems/evermatter/commit/c16435ee55b2ca6642ced3f17f522f25845a1d0b))
* **release:** keep stored Cloud names, move provenance assets and accept both image-family predicate types ([#3919](https://github.com/substrate-systems/evermatter/issues/3919)) ([6f47330](https://github.com/substrate-systems/evermatter/commit/6f473302438738f6e40aa5118e287361cccbe7cc))
* **skills:** give vault skills the reach of a client's own skills ([#3703](https://github.com/substrate-systems/evermatter/issues/3703)) ([c460082](https://github.com/substrate-systems/evermatter/commit/c460082689aa8aa6e9ae439276665b864f1ab38d))
* **store:** start and migrate vaults in store mode behind unreleased capabilities ([#3878](https://github.com/substrate-systems/evermatter/issues/3878)) ([4be3b22](https://github.com/substrate-systems/evermatter/commit/4be3b228d24f6ae16169ec175111e7aba42adca2))


### Bug Fixes

* **budget:** bound the cold census walk and keep budget-cut packets out of the cache ([#3925](https://github.com/substrate-systems/evermatter/issues/3925)) ([03e9feb](https://github.com/substrate-systems/evermatter/commit/03e9feb4cc2dfd4946d383d5245f7326e89fa21c))
* **budget:** keep partial activation reads honest at manifest cuts ([#3868](https://github.com/substrate-systems/evermatter/issues/3868)) ([33e7ef5](https://github.com/substrate-systems/evermatter/commit/33e7ef5d7c0514991b206404155437eee7fdb7f9))
* **catalogue:** fold store writes after a standby makes the kb registry live ([#3823](https://github.com/substrate-systems/evermatter/issues/3823)) ([f968eb6](https://github.com/substrate-systems/evermatter/commit/f968eb6071a3f4e04019c037f4210182e622509a))
* **cloud:** alert on stopped etcd snapshots and quote export advice for PowerShell ([#3909](https://github.com/substrate-systems/evermatter/issues/3909)) ([2146822](https://github.com/substrate-systems/evermatter/commit/2146822d6f21ca3388e10db29aafbb30cd8c302a))
* **cloud:** close review follow-ups for cell labels, export advice and the relay rehearsal ([#3921](https://github.com/substrate-systems/evermatter/issues/3921)) ([1d5b52d](https://github.com/substrate-systems/evermatter/commit/1d5b52d45392a1fa13986575e28aa85b7b122ba9))
* **cloud:** count every webhook that can stop a cell write in the upgrade check ([#3910](https://github.com/substrate-systems/evermatter/issues/3910)) ([783d836](https://github.com/substrate-systems/evermatter/commit/783d8361b895df7dad809180e7ce5a0d8de65ec5))
* **episodes:** link a page that save_episode's about names by its short id ([#3929](https://github.com/substrate-systems/evermatter/issues/3929)) ([f82a95f](https://github.com/substrate-systems/evermatter/commit/f82a95f8ec8f905cb8765aabb323cef2f6bc3090))
* **episodes:** save a recap whose about names no page, and name what it skipped ([#3915](https://github.com/substrate-systems/evermatter/issues/3915)) ([e58ee1b](https://github.com/substrate-systems/evermatter/commit/e58ee1b92edae3b706e5ad44ef25d79115c7d81f))
* **intake:** stop short store locks hiding the failed-save count ([#3906](https://github.com/substrate-systems/evermatter/issues/3906)) ([cfa518d](https://github.com/substrate-systems/evermatter/commit/cfa518dc60dba2df71ccc136f38523848efa7748))
* **layout:** hide withheld folders from restricted index pages ([#3901](https://github.com/substrate-systems/evermatter/issues/3901)) ([4f11560](https://github.com/substrate-systems/evermatter/commit/4f115602bcfe059405f2efe10944eb778cc25319))
* **layout:** keep hand-written Entities index rows and decide them for restricted readers ([#3916](https://github.com/substrate-systems/evermatter/issues/3916)) ([253f516](https://github.com/substrate-systems/evermatter/commit/253f516c6a081d6a8be949abafa9a31a6da9dc4e))
* **media:** follow-ups to Cloud image views ([#3898](https://github.com/substrate-systems/evermatter/issues/3898)) ([02ad4c2](https://github.com/substrate-systems/evermatter/commit/02ad4c247136d86f8e680a3a70e607a260177ea0))
* **query:** order groups by aggregates and name the fix in collection refusals ([#3852](https://github.com/substrate-systems/evermatter/issues/3852)) ([cbaf61a](https://github.com/substrate-systems/evermatter/commit/cbaf61a50cbe1001367a29b283b8e13b13967800))
* **recall:** build the recall index in batches as it walks the vault ([#3911](https://github.com/substrate-systems/evermatter/issues/3911)) ([3b0902c](https://github.com/substrate-systems/evermatter/commit/3b0902cae06b57996c3fa86858f7ed2e871ea74c))
* **store:** build a restricted reader's index pages from the scaffold and released counts ([#3928](https://github.com/substrate-systems/evermatter/issues/3928)) ([7e303ae](https://github.com/substrate-systems/evermatter/commit/7e303aeea9f62973c431243dd58cac87a94d2818))
* **store:** close and archive the store page-visibility change ([#3876](https://github.com/substrate-systems/evermatter/issues/3876)) ([f0fe664](https://github.com/substrate-systems/evermatter/commit/f0fe6649e0fc5b170b4d5f949ecfc8155a2345db))
* **store:** finish a service stop under load and steady six flaky tests ([#3926](https://github.com/substrate-systems/evermatter/issues/3926)) ([57ce9ef](https://github.com/substrate-systems/evermatter/commit/57ce9efdee5eb999c7cf4a6d43b3cebe0c7ce606))
* **store:** return a save's details while the store thread is busy ([#3894](https://github.com/substrate-systems/evermatter/issues/3894)) ([28920fa](https://github.com/substrate-systems/evermatter/commit/28920fa27ef218137355108175390997631d9431))


### Performance

* **query:** spend less CPU per row in analytics scans ([#3930](https://github.com/substrate-systems/evermatter/issues/3930)) ([844f7fc](https://github.com/substrate-systems/evermatter/commit/844f7fcb5a29ca5d0ff1da3d13589c454a32fbd4))
* **store:** keep view decisions for every reader of a writer tenure ([#3914](https://github.com/substrate-systems/evermatter/issues/3914)) ([e43875e](https://github.com/substrate-systems/evermatter/commit/e43875ea43cbf6e9a174752f3d90a77ba6da4127))
* **store:** let the periodic file sweep give way to requests ([#3815](https://github.com/substrate-systems/evermatter/issues/3815)) ([e189c8c](https://github.com/substrate-systems/evermatter/commit/e189c8c2a3abe7656067f4851e89f8eee0eafc00))


## [0.232.0](https://github.com/substrate-systems/evermatter/compare/v0.231.0...v0.232.0) (2026-12-09)


### What's new

- **Your install can take the new name**

  New installs now use the Evermatter name\, and an existing install can switch to it when you ask\, with a way back if you change your mind\.

- **Rename old note ids\, with an undo**

  On your own computer\, your assistant can now move older notes to the new id name after a preview\, and undo it in the same vault folder without losing edits you made since\.

- **Export advice is clearer**

  When an export request cannot start\, Evermatter now says what to change\.

- **Saving stays responsive during maintenance**

  Saving a page no longer stalls while Evermatter maintains memory\, and your assistant can confirm a maintenance start and follow it instead of saying the outcome is unknown\.

- **More services move with your data**

  Moving your data to the new folder names now also moves services set up in extra setting files\, and undoing the move puts their settings back\.

- **Failed saves tell you why**

  When a save fails\, your assistant names the note and the reason in its next reply until you dismiss it or the same save goes through\, and text that ends in tags now saves\.

- **Failed saves named on a busy service**

  Your assistant now names the saves that failed\, even while the service is busy\.


### Features

* **cloud:** read cell namespaces under both the exomem and evermatter names ([#3885](https://github.com/substrate-systems/evermatter/issues/3885)) ([9db7c56](https://github.com/substrate-systems/evermatter/commit/9db7c5649dcb94702e758123d7485b380ec6fb3e))
* **identity:** rename stored note identity keys to evermatter_id as a governed job, with its rollback ([#3803](https://github.com/substrate-systems/evermatter/issues/3803)) ([94a7508](https://github.com/substrate-systems/evermatter/commit/94a7508261c40d1fb8d88d9d74db21ff8db4ed2b))
* **install:** install under the evermatter names and move an existing install on request ([#3884](https://github.com/substrate-systems/evermatter/issues/3884)) ([e61d9d6](https://github.com/substrate-systems/evermatter/commit/e61d9d61178d8bb20c791a47fc7cf31fb4214955))
* **k3s:** keep cluster credentials out of the config and rotate them by procedure ([#3895](https://github.com/substrate-systems/evermatter/issues/3895)) ([5c05b91](https://github.com/substrate-systems/evermatter/commit/5c05b91ee2569a9d0fa5140536b0ae86d6aeabc7))


### Bug Fixes

* **census:** keep a call's ledger row when the SDK moves an extension id ([#3886](https://github.com/substrate-systems/evermatter/issues/3886)) ([5dcf949](https://github.com/substrate-systems/evermatter/commit/5dcf949a541668c4feeb66942760baea47f2c5c3))
* **cloud:** correct export request cleanup and guidance ([#3887](https://github.com/substrate-systems/evermatter/issues/3887)) ([b6b1855](https://github.com/substrate-systems/evermatter/commit/b6b18558a1519eb7cc54d45cd604dace8bd08efd))
* **cloud:** harden protected export execution and its chart ([#3888](https://github.com/substrate-systems/evermatter/issues/3888)) ([cde03f7](https://github.com/substrate-systems/evermatter/commit/cde03f79dcca11dbbdebc99cce0c0efac03d51e5))
* **cloud:** keep a large cell's upgrade waiting while it rebuilds its catalogue ([#3904](https://github.com/substrate-systems/evermatter/issues/3904)) ([660607c](https://github.com/substrate-systems/evermatter/commit/660607ca14d4d6721c9df1f54ae7b1f1a2fe8cba))
* **jobs:** let saves through a reconcile and confirm maintenance starts ([#3877](https://github.com/substrate-systems/evermatter/issues/3877)) ([5b2f4d3](https://github.com/substrate-systems/evermatter/commit/5b2f4d39ad8d222bd85add300847d52228f5f049))
* **ocr:** withhold doubted words beside right-to-left marks; warm the second reader everywhere ([#3817](https://github.com/substrate-systems/evermatter/issues/3817)) ([20cb0b2](https://github.com/substrate-systems/evermatter/commit/20cb0b28d8b9571e45e5f936bd13d344806f2c21))
* **state-move:** find the service pin wherever systemd reads it ([#3874](https://github.com/substrate-systems/evermatter/issues/3874)) ([c2a5980](https://github.com/substrate-systems/evermatter/commit/c2a59805df1d86656dd871705d7a12c7e2bf5aa1))
* **write-intake:** name every failed save in the next reply until it is corrected or dismissed ([#3774](https://github.com/substrate-systems/evermatter/issues/3774)) ([8bc06b9](https://github.com/substrate-systems/evermatter/commit/8bc06b9fd7de212a5406842a4468b7cf5cb20dc5))


## [0.231.0](https://github.com/substrate-systems/evermatter/compare/v0.230.0...v0.231.0) (2026-12-08)


### What's new

- **Cloud downloads give you a link**

  On Evermatter Cloud\, asking your assistant for a stored file now gives you a link to download it\.

- **Transcripts no longer skip speech**

  Recordings transcribed without a graphics card\, including in Evermatter Cloud\, no longer lose stretches of speech and finish sooner\, so transcribing one again recovers what was missed\.

- **Index folders are easier to browse**

  Index pages now name each folder in plain text instead of linking to a folder that has no page\.

- **Collections left in files move in later**

  If a collection stays in note files after your vault switches to the new storage\, your assistant can move it in\, and anything it cannot carry waits for your confirmation\.


### Features

* **cloud:** give a person a download link from Cloud ([#3853](https://github.com/substrate-systems/evermatter/issues/3853)) ([fdc1ca4](https://github.com/substrate-systems/evermatter/commit/fdc1ca4c982c5bf308b8478dda8cee01397f87d9))
* **media:** show stored images to agents on Cloud cells that select images ([#3864](https://github.com/substrate-systems/evermatter/issues/3864)) ([d2ac7ff](https://github.com/substrate-systems/evermatter/commit/d2ac7ffb87e411585c4ee443f72c95560750d5e0))
* **store-mode:** move leftover file collections into a store-mode vault ([#3805](https://github.com/substrate-systems/evermatter/issues/3805)) ([5145670](https://github.com/substrate-systems/evermatter/commit/51456705dcb46a647fb8cd649e13227ec0d796ca))


### Bug Fixes

* **bench:** play every vault suite case on a real store-mode copy ([#3875](https://github.com/substrate-systems/evermatter/issues/3875)) ([7b982df](https://github.com/substrate-systems/evermatter/commit/7b982df2c2a299445755553319570c7acf5eb7f8))
* **layout:** name folders in index pages and drop nested-only text ([#3870](https://github.com/substrate-systems/evermatter/issues/3870)) ([6bd6bd0](https://github.com/substrate-systems/evermatter/commit/6bd6bd0fd7faf228862e72420a1747d6a9398380))
* **sources:** send a recording's transcript fix to reprocessing ([#3883](https://github.com/substrate-systems/evermatter/issues/3883)) ([7a870d0](https://github.com/substrate-systems/evermatter/commit/7a870d07b31e223bfed661ef8b68856b7800edef))
* **speech:** stop offline transcripts from dropping speech ([#3882](https://github.com/substrate-systems/evermatter/issues/3882)) ([0e7bd7d](https://github.com/substrate-systems/evermatter/commit/0e7bd7de17343e60d6ee72605a5e1f77f17ca5ff))


## [0.230.0](https://github.com/substrate-systems/evermatter/compare/v0.229.0...v0.230.0) (2026-12-08)


### What's new

- **Attached files are kept while space remains**

  A file you attach is now kept while the disk has real room\, a refused send can be tried again\, several files can go in one request\, and Evermatter warns you before the disk runs low\.

- **Hidden pages no longer shape search order**

  On new storage\, apps limited to part of your memory rank search results using only the pages they may see\, and see the activity log and index pages without the entries and counts of hidden pages\.

- **Moving to the new folder names is safer**

  Moving your data to the new Evermatter folder names now waits until your background service is really running again\, leaves unrelated services alone\, and tells you exactly which old setting to change\.

- **Your goals reach new sessions at once**

  Your assistant now sees your standing goals for the project you are working on as soon as a session starts\.

- **Source list shows plain folder names**

  The list of your saved sources by type now names each folder in plain words\, instead of a link that opened an empty page\.

- **Memory answers give up on time**

  When your machine is busy\, memory answers and session start now stop at their time limit and say what they left out\, instead of running long and arriving after your assistant stopped waiting\.

- **Unclear saves are refused at once**

  When Evermatter is busy\, an observation that is blank or split across lines\, or an edit that names a record or plan item by anything but its id\, is now refused right away instead of failing later\.


### Features

* **cloud:** call the Substrate API at its evermatter routes and host ([#3847](https://github.com/substrate-systems/evermatter/issues/3847)) ([63f35fa](https://github.com/substrate-systems/evermatter/commit/63f35fa0ee3e3af4c295a39f7b91dce928f4af62))
* **platform:** route the OpenAI domain challenge to the Cloud gateway ([#3816](https://github.com/substrate-systems/evermatter/issues/3816)) ([3f77646](https://github.com/substrate-systems/evermatter/commit/3f77646865e97844f75cf26dd64cdd18b106e04f))
* Serve a project's goals to the sessions that work in it ([#3768](https://github.com/substrate-systems/evermatter/issues/3768)) ([1caeb9e](https://github.com/substrate-systems/evermatter/commit/1caeb9e93a32b299076a8d6f75f3ec5491d823e8))
* **store:** re-land restricted reads from one page cut per request ([#3792](https://github.com/substrate-systems/evermatter/issues/3792)) ([d29c31d](https://github.com/substrate-systems/evermatter/commit/d29c31da6686ac6bcf17e0fa92fe3ba8c9a6b46e))


### Bug Fixes

* **budget:** hold the request budget on the stages that ran past it ([#3828](https://github.com/substrate-systems/evermatter/issues/3828)) ([d197175](https://github.com/substrate-systems/evermatter/commit/d197175c2c925ae3e0472e28a862852bdf848fcc))
* **cloud:** start no upgrade while the deploy tier's admission is down ([#3865](https://github.com/substrate-systems/evermatter/issues/3865)) ([2bd33aa](https://github.com/substrate-systems/evermatter/commit/2bd33aa806334ebe299bf49372607a5dd0cfac0f))
* **intake:** refuse a busy save that its commit is certain to refuse before it queues ([#3744](https://github.com/substrate-systems/evermatter/issues/3744)) ([5b94d6d](https://github.com/substrate-systems/evermatter/commit/5b94d6de70689e2a4c3e3e05fdf5022bf7801429))
* **layout:** wait for a readable layout before media children start, and fix root-layout leftovers ([#3787](https://github.com/substrate-systems/evermatter/issues/3787)) ([6560330](https://github.com/substrate-systems/evermatter/commit/656033073beb6d4aecf21e76ededf79303b16a31))
* **records:** retry a store-mode flip while an import reads its source ([#3863](https://github.com/substrate-systems/evermatter/issues/3863)) ([7552ae0](https://github.com/substrate-systems/evermatter/commit/7552ae059f27dff2009848bc7886f54eda1f6a89))
* **state:** make move-state count a service as up only when it stays running ([#3855](https://github.com/substrate-systems/evermatter/issues/3855)) ([81b1f07](https://github.com/substrate-systems/evermatter/commit/81b1f0792a536e55b2992b55c85287603816ef55))
* **uploads:** keep originals until the disk is full, and take several files per ticket call ([#3767](https://github.com/substrate-systems/evermatter/issues/3767)) ([8849b73](https://github.com/substrate-systems/evermatter/commit/8849b7319fb7e3512f6e703abff5a3fa2d7ec349))


## [0.229.0](https://github.com/substrate-systems/evermatter/compare/v0.228.0...v0.229.0) (2026-12-08)


### What's new

- **Collection pages keep updating**

  Collection pages now finish updating while you keep working\, instead of sometimes pausing for a while with changes still waiting to show\.

- **Saved uploads no longer report failure**

  An uploaded file that was saved is no longer reported as failed when the reply confirming the save did not arrive\.

- **Your saved settings can move to the new name**

  Evermatter can now move the settings and import history it keeps on a Mac\, Linux or Windows computer to its new name in one step\, moving every background service that uses them too\.

- **Saved exports become Records**

  When you save a spreadsheet or data export\, your assistant can now keep its tables as Records and refresh them from a newer export of the same data\.

- **Subtitles link to their recording**

  Evermatter now links a saved subtitles file to its recording\, and subtitles saved first become the recording\'s text\, so it is not transcribed again\.

- **Saves stay quick after a refresh**

  Saving several notes in a row no longer pauses while your vault refreshes itself in the background\.

- **Assistants can take turns saving**

  Assistants can take turns adding to your notes\, and your assistant can see when a later save writes to the same place as a failed save\.

- **Recall stays quick while upkeep runs**

  When your assistant recalls or saves while Evermatter is tidying up in the background\, it now answers sooner\, because the background work pauses for it\.

- **Each name keeps one spelling**

  Saving a note or file under a name or folder that differs from an existing one only in capital letters now stops and names the existing one\, so each name keeps one spelling\.

- **Saves are kept when a sign\-in check is slow**

  When the service is too busy to finish checking your sign\-in\, it now keeps most saves and checks your sign\-in before it writes them\, instead of turning them away\.

- **Affiliations say when they are not links**

  When your assistant saves someone with an affiliation\, it now says the affiliation is kept as text\, not a link\, and how to link it\. Changing what kind of page a page is now gets the exact fix\.

- **Repeated\-failure alerts cover stored records**

  The alert that a failure keeps recurring now also works for records that Evermatter keeps in its database\, not only for records kept as pages\, so your assistant sees repeats there too\.

- **Recall is ready sooner after a restart**

  After Evermatter restarts\, your assistant gets your memory back sooner\, instead of answering that it is still warming up\.

- **Observations link pages by reference**

  An observation can now link to a page by the reference that reading the page gives you\, instead of being refused as if the page did not exist\.

- **New notes carry an Evermatter id**

  New notes now carry an Evermatter id at the top where they used to carry an Exomem id\, and your older notes keep working without any change\.

- **Shared reads answer during saves**

  When someone you share records with\, or an app you connected\, reads them while a large save or import runs\, they now get an answer instead of waiting\, and a title lookup that fails says why\.

- **Newer access setup keeps notes as files**

  If you moved your vault\'s access rules to the newer setup\, its notes stay as files for now\. If it was switched earlier\, the service now explains how to switch it back\.

- **Saves after record edits stay quick**

  Saving a note soon after you change records in one collection no longer re\-checks the views of your other collections\, so that save finishes sooner\.


### Features

* **cli:** replace a protected Cloud export from the terminal ([#3839](https://github.com/substrate-systems/evermatter/issues/3839)) ([b73b845](https://github.com/substrate-systems/evermatter/commit/b73b8458d46b9d8cb82efa2324056e326954d8b5))
* **cloud:** hold an hourly backup retention floor that the controller cannot lower ([#3791](https://github.com/substrate-systems/evermatter/issues/3791)) ([6357fd0](https://github.com/substrate-systems/evermatter/commit/6357fd016abf8f84252d3812f7ee01c685eddabb))
* **cloud:** let the protected executor register a cell's import reply key ([#3818](https://github.com/substrate-systems/evermatter/issues/3818)) ([6c3d0f5](https://github.com/substrate-systems/evermatter/commit/6c3d0f5ae88aac116cbae21f76d78c912cae1d79))
* **cloud:** publish protected owner exports through the executor, not the cloud controller ([#3838](https://github.com/substrate-systems/evermatter/issues/3838)) ([b6c4b9a](https://github.com/substrate-systems/evermatter/commit/b6c4b9afb867c9cbd3c50ca725d71b1df316e1e6))
* **cloud:** verify each release's cell image and stop upgrades that Kyverno outages would block ([#3826](https://github.com/substrate-systems/evermatter/issues/3826)) ([287d56f](https://github.com/substrate-systems/evermatter/commit/287d56fafe2766460919058bcfb724a99331e215))
* **headers:** accept the x-evermatter- spelling of every internal header we read ([#3832](https://github.com/substrate-systems/evermatter/issues/3832)) ([14092cd](https://github.com/substrate-systems/evermatter/commit/14092cd546a7325d3272774e2d943fa17760d9aa))
* **identity:** write evermatter_id and evermatter:// references ([#3759](https://github.com/substrate-systems/evermatter/issues/3759)) ([7c903a1](https://github.com/substrate-systems/evermatter/commit/7c903a1a7af525cd002116dfae2d2034222b4666))
* **records:** answer reads under release rules while a job runs ([#3722](https://github.com/substrate-systems/evermatter/issues/3722)) ([99c38da](https://github.com/substrate-systems/evermatter/commit/99c38daf0afe2f13e9a9024eb986de46937c2a73))
* **state:** add evermatter move-state and let readers fall back to the old names ([#3825](https://github.com/substrate-systems/evermatter/issues/3825)) ([5b0f18b](https://github.com/substrate-systems/evermatter/commit/5b0f18b74cb44f65a3fb4b49abad38acf6f9c35e))
* **store:** keep one spelling per page and folder name in a store-mode vault ([#3807](https://github.com/substrate-systems/evermatter/issues/3807)) ([0b5be31](https://github.com/substrate-systems/evermatter/commit/0b5be31f97dc8ea702d5a44ee8159d09da751f2f))


### Bug Fixes

* **collection-store:** keep view decisions of collections a commit did not write ([#3773](https://github.com/substrate-systems/evermatter/issues/3773)) ([57dce4a](https://github.com/substrate-systems/evermatter/commit/57dce4a42af2bf394444c907617cbf12c9964d05))
* **entities:** check kind edits against the page's own entity types ([#3798](https://github.com/substrate-systems/evermatter/issues/3798)) ([268678a](https://github.com/substrate-systems/evermatter/commit/268678a1df61ca022b8dae66b56a0049a2181ada))
* **identity:** close the review follow-ups on the reserved-identity gate and publication holds ([#3784](https://github.com/substrate-systems/evermatter/issues/3784)) ([63d419f](https://github.com/substrate-systems/evermatter/commit/63d419f4d11b1f731c0fe99d69729d34ad901164))
* **intake:** keep a save when its login check cannot finish in time ([#3800](https://github.com/substrate-systems/evermatter/issues/3800)) ([7db2b75](https://github.com/substrate-systems/evermatter/commit/7db2b75ac61e1ec7b27ad0f22525f9bc08500a20))
* **intake:** let saves from different logins take turns ([#3822](https://github.com/substrate-systems/evermatter/issues/3822)) ([5b661a0](https://github.com/substrate-systems/evermatter/commit/5b661a05c53d6e1ba2dc848ce48f336432a6abc8))
* **layout:** refuse page commands on an unreadable layout, and finish the root-layout follow-ups ([#3766](https://github.com/substrate-systems/evermatter/issues/3766)) ([c892ce5](https://github.com/substrate-systems/evermatter/commit/c892ce52049ca8a420143c7dc1feb1e02f81d286))
* **listing:** show Evermatter only in plugin listings ([#3819](https://github.com/substrate-systems/evermatter/issues/3819)) ([80f49ab](https://github.com/substrate-systems/evermatter/commit/80f49abd4f1627b2ec7d4f3b078d6893a91bbbf2))
* **main:** bring the populated core under its ceiling and spell the test tombstone as stored ([#3811](https://github.com/substrate-systems/evermatter/issues/3811)) ([7c77204](https://github.com/substrate-systems/evermatter/commit/7c772043e3c6a4c881b4c5a4c7b337b729e2795d))
* **observe:** link a page named by its memory ref ([#3790](https://github.com/substrate-systems/evermatter/issues/3790)) ([cb8cfc4](https://github.com/substrate-systems/evermatter/commit/cb8cfc4bc91c41a86cca6c11308b2fc40d50adca))
* **ocr:** fetch the second reader's model with warm, and record OCR acceptance ([#3809](https://github.com/substrate-systems/evermatter/issues/3809)) ([83f8324](https://github.com/substrate-systems/evermatter/commit/83f8324aaefb4dbeec087d98143607dcb69555c4))
* **records:** draft saved tables in every vault; archive transcript matching ([#3808](https://github.com/substrate-systems/evermatter/issues/3808)) ([4bf577c](https://github.com/substrate-systems/evermatter/commit/4bf577c40593b348f0e21effabbf7c8cf16794c3))
* **records:** make the repeated-failure alert work on stored records ([#3700](https://github.com/substrate-systems/evermatter/issues/3700)) ([d3bb89f](https://github.com/substrate-systems/evermatter/commit/d3bb89fb71b892c6ccf0386c81bfea15a3d54da0))
* **records:** refuse imports cleanly during a store rollback and for old nested source paths ([#3856](https://github.com/substrate-systems/evermatter/issues/3856)) ([a7c7091](https://github.com/substrate-systems/evermatter/commit/a7c7091c220046fbf3c0672cf786700139827f51))
* **semantic:** keep the enrichment memo to its own lineage and steady the import-yield tests ([#3850](https://github.com/substrate-systems/evermatter/issues/3850)) ([0ae1e48](https://github.com/substrate-systems/evermatter/commit/0ae1e48dcd9d9adeeee2df635953c4137f8a8da0))
* **served-context:** read a retained row whose memory ref names no page now ([#3834](https://github.com/substrate-systems/evermatter/issues/3834)) ([cebc83e](https://github.com/substrate-systems/evermatter/commit/cebc83ebc222e77a133c9c6abf3332f625ab5159))
* **state:** restore main's guard tests after the state move ([#3857](https://github.com/substrate-systems/evermatter/issues/3857)) ([d8fd523](https://github.com/substrate-systems/evermatter/commit/d8fd5237aedc1af9b375fd1d012c03355b69e118))
* **store:** keep views windows progressing under steady requests ([#3840](https://github.com/substrate-systems/evermatter/issues/3840)) ([2ad762b](https://github.com/substrate-systems/evermatter/commit/2ad762b7cc5c9499849283ccdea9ccd76c078247))
* **store:** let background reconcile work yield to requests ([#3833](https://github.com/substrate-systems/evermatter/issues/3833)) ([55e4a19](https://github.com/substrate-systems/evermatter/commit/55e4a1925a9b964ffb9ff7d7604fa3b89b8d55b7))
* **store:** refuse store mode for a vault with an enrolled governance catalog ([#3758](https://github.com/substrate-systems/evermatter/issues/3758)) ([5d2498b](https://github.com/substrate-systems/evermatter/commit/5d2498b07315ecbde026e3701d34acc7652b3390))
* **transfer:** answer a stored upload's withheld reply as stored, never 500 ([#3851](https://github.com/substrate-systems/evermatter/issues/3851)) ([8fa16b6](https://github.com/substrate-systems/evermatter/commit/8fa16b621570af5d62e295e5872725c250202f3b))
* **upgrade:** let a second service upgrade while the default canary fails ([#3799](https://github.com/substrate-systems/evermatter/issues/3799)) ([55c35df](https://github.com/substrate-systems/evermatter/commit/55c35df0f261a330ba20d9b7ae1cf9e1d8fce45c))
* **views:** keep collection pages publishing, plus review follow-ups ([#3858](https://github.com/substrate-systems/evermatter/issues/3858)) ([1af1dd1](https://github.com/substrate-systems/evermatter/commit/1af1dd111e88755bb00f533b6a32140e4f079446))
* **warmup:** start the identity inventory at cold start and report a one-worker cutover as not applicable ([#3793](https://github.com/substrate-systems/evermatter/issues/3793)) ([c12e1bb](https://github.com/substrate-systems/evermatter/commit/c12e1bb163ad8b6d0eb6aac887a55afd3f761a98))


### Performance

* **semantic:** keep a save's enrichment across store corpus rebuilds ([#3835](https://github.com/substrate-systems/evermatter/issues/3835)) ([67e11c8](https://github.com/substrate-systems/evermatter/commit/67e11c81ea36e2adc0030a4ec033e24e768fc34e))


## [0.228.0](https://github.com/substrate-systems/evermatter/compare/v0.227.0...v0.228.0) (2026-12-06)


### What's new

- **Refused table rows name the field**

  A table row that was refused while it waited its turn now tells you which field to fix\, instead of saying the save could not be confirmed\.

- **Changing a page into a person keeps its links**

  Your assistant can now turn a note about someone into a person page in one step with every link kept\, and saving a new person no longer fails over an unclear link to someone else\.

- **Saves go through and say what to do next**

  Saves no longer fail with a login error when Evermatter is busy\, your assistant can cite a source it just saved\, and a refused save says what to send instead and whether anything was saved\.

- **Transcripts find their recording**

  Save the transcript of a recording you keep\, and the two are linked by what is said\. The recording can use your text instead of making its own\, and removing the link undoes it\.

- **Saves wait less on a large vault**

  Saving a page on a large vault now waits much less on background work\, so your assistant\'s saves finish sooner\.

- **Media space check reads less**

  Evermatter\'s regular check for media that can be stored elsewhere to save space now reads only those files\, not every note\, so it slows your saves less\.

- **Your preferences stay in recall after a restart**

  After Evermatter restarts or updates\, your assistant sees your standing preferences\, recorded positions and topic profiles as soon as start\-up finishes\, not only after you next save something\.

- **The plugin is now called Evermatter**

  The Evermatter plugin for Claude and ChatGPT now has the Evermatter name throughout\. After you switch to it\, sign in to your account once more\.

- **Lost originals return without a restart**

  A stored original that went missing or was damaged can now be brought back from a backup while Evermatter keeps answering\, with no restart and no pause\.

- **Find photos by Japanese or Russian text**

  Photos whose Japanese or Russian writing was read poorly can now be read a second time\, so you can find them by the words they show\.

- **Find sideways phone photos by their text**

  Text in a phone photo taken in portrait that you add from now on is read the right way up\, so you can find the photo by the words it shows\.

- **Instructions return while due items wait**

  Your assistant still gets the instructions when the list of due items takes too long\, and Evermatter tells it the list is missing\.

- **Collection conversion runs on more vaults**

  You can now convert your collections from the command line on a vault that keeps its notes in its database\, and the command says what to do first when a collection still needs moving\.

- **New vaults keep notes at the top level**

  A new vault now keeps its notes in folders at its top level\, named after their titles\, with no extra Knowledge Base or Notes folder in between\.

- **A save with a mistake in it says so at once**

  When your assistant sends a save that is missing something it needs\, such as what kind of file it is\, it now hears what to fix at once instead of waiting minutes for an unclear answer\.

- **Plan setup says what to change**

  When your assistant sets up a plan list that lacks standard parts\, Evermatter now adds them\, or names each part to change\, instead of refusing without a reason\.

- **Read a note right after saving it**

  A note you just saved can be read straight away\, while search catches up\.

- **Interrupted copies no longer fill the disk**

  If copying your lists into your notes folder keeps getting cut off\, leftover copies no longer fill your disk\: after two\, new copies wait until you delete them\, and your saves keep working\.

- **Save follow\-ups stay correct after a restart**

  After a restart or a busy moment\, the notes still waiting to be logged in your records stay correct\, and a save reply says when it could not show a follow\-up\.

- **Withheld plans stay out of recall**

  Apps limited to part of your memory no longer see\, in recall\, the names of plans that are kept from them\, while the plans they may read still show\.

- **New links are checked for a direction**

  When your assistant adds a new kind of link and does not say which side acts on the other\, Evermatter now points this out so the assistant can fix the link\.


### Features

* **cloud:** restore one original from a backup without writing into the cell ([#3733](https://github.com/substrate-systems/evermatter/issues/3733)) ([ba22cfe](https://github.com/substrate-systems/evermatter/commit/ba22cfef6e578b4bd706a42608e8f5b3cb100be1))
* **entities:** keep links when entity pages are created or change kind ([#3756](https://github.com/substrate-systems/evermatter/issues/3756)) ([8f7b013](https://github.com/substrate-systems/evermatter/commit/8f7b013c2a7fee21d277cdbbfd692101dbde12f0))
* **layout:** create new vaults in the root layout, with flat areas, unique title names and short links ([#2911](https://github.com/substrate-systems/evermatter/issues/2911)) ([ec3b518](https://github.com/substrate-systems/evermatter/commit/ec3b518fa2f57d8f818fa6a77014e1560707d791))
* list Evermatter Cloud in the MCP Registry beside the local package ([#3788](https://github.com/substrate-systems/evermatter/issues/3788)) ([6683f89](https://github.com/substrate-systems/evermatter/commit/6683f89b1167ad8ead69f5e925450da8d597dfb1))
* **media:** link a saved transcript to its recording ([#3727](https://github.com/substrate-systems/evermatter/issues/3727)) ([f9cd322](https://github.com/substrate-systems/evermatter/commit/f9cd3221d6fcdc72579a812b5c04bd16126a933c))
* **ocr:** read Japanese and Cyrillic photo text a second time with RapidOCR ([#3751](https://github.com/substrate-systems/evermatter/issues/3751)) ([e72bc81](https://github.com/substrate-systems/evermatter/commit/e72bc81798d46df1e6d6764274ea05f9ee64a8c8))
* **records:** keep the tables of a saved export as Records ([#3726](https://github.com/substrate-systems/evermatter/issues/3726)) ([565e913](https://github.com/substrate-systems/evermatter/commit/565e913beac3417d799a4374a96aa6c6ff6bd096))
* **store:** admit restricted reads from one page cut per request ([#3771](https://github.com/substrate-systems/evermatter/issues/3771)) ([73cfce8](https://github.com/substrate-systems/evermatter/commit/73cfce8ff6f29f15f321eab014d491e1c6f14d81))
* **store:** convert collections on store-mode vaults ([#3747](https://github.com/substrate-systems/evermatter/issues/3747)) ([c66864a](https://github.com/substrate-systems/evermatter/commit/c66864ac6e3d06f8d760db9752f5045c23bc2127))
* **vocabulary:** warn when a new relation inherits its direction ([#3724](https://github.com/substrate-systems/evermatter/issues/3724)) ([a870b57](https://github.com/substrate-systems/evermatter/commit/a870b5776007beb126996eefe8266ec16bcdabaf))


### Bug Fixes

* **bench:** leave a search index rebuild out of the outcome suite's case check ([#3742](https://github.com/substrate-systems/evermatter/issues/3742)) ([8f97787](https://github.com/substrate-systems/evermatter/commit/8f97787b8aa17fabbc65a75952edd511ffcf3604))
* **bench:** serve the vault suite's copy in store mode and wait for whole recall ([#3761](https://github.com/substrate-systems/evermatter/issues/3761)) ([55520a6](https://github.com/substrate-systems/evermatter/commit/55520a666ae418628f37e8dab45ff1ba4a0ed41a))
* **bootstrap:** tell the agent when due items run out of time ([#3709](https://github.com/substrate-systems/evermatter/issues/3709)) ([30493b6](https://github.com/substrate-systems/evermatter/commit/30493b67fe05d2f187fceab5f173a5b41af41907))
* **identity:** finish the change-log follow-ups and hold publication at two leftover copies ([#3746](https://github.com/substrate-systems/evermatter/issues/3746)) ([4ca04ae](https://github.com/substrate-systems/evermatter/commit/4ca04ae377f91c14d846ff3efc195097ed9b488d))
* **media:** bind the vault's layout in the media, sensor and video-frame children ([#3781](https://github.com/substrate-systems/evermatter/issues/3781)) ([7898fa8](https://github.com/substrate-systems/evermatter/commit/7898fa8fc52d9f2024f7ce991d209480b5d4b272))
* **media:** let a removed transcript link give the recording its own text ([#3780](https://github.com/substrate-systems/evermatter/issues/3780)) ([5a06ff2](https://github.com/substrate-systems/evermatter/commit/5a06ff29b40da0b6e51f1bec7832a3bcda013439))
* **media:** stop the offload scan from re-reading every note on each pass ([#3763](https://github.com/substrate-systems/evermatter/issues/3763)) ([ff26327](https://github.com/substrate-systems/evermatter/commit/ff26327d2d7c41b787a64eb27d28577eaad8e359))
* **planning:** name each failing core field, scaffold them, and ship a Planning example ([#3735](https://github.com/substrate-systems/evermatter/issues/3735)) ([58d625d](https://github.com/substrate-systems/evermatter/commit/58d625d1f9c05c17f39214d6ed363e601c29225a))
* **plugins:** name the client plugin evermatter ([#3346](https://github.com/substrate-systems/evermatter/issues/3346)) ([017a1d7](https://github.com/substrate-systems/evermatter/commit/017a1d7b2adbd228577485f8d2e1a006cb3848d0))
* **recall:** keep plans withheld from a reader out of its recall map ([#3734](https://github.com/substrate-systems/evermatter/issues/3734)) ([7cfe945](https://github.com/substrate-systems/evermatter/commit/7cfe9455e85c0789a51b76b3c99e04aae77341a0))
* **recall:** keep standing preferences and positions in recall after a restart on an inherited link graph ([#3762](https://github.com/substrate-systems/evermatter/issues/3762)) ([e7dd665](https://github.com/substrate-systems/evermatter/commit/e7dd6659f774b5981a2ac62a45690781079ecb2d))
* **records:** end a queued save that the schema refused as that refusal ([#3783](https://github.com/substrate-systems/evermatter/issues/3783)) ([6e841d2](https://github.com/substrate-systems/evermatter/commit/6e841d2275e03319b8243543b2f78d8e80c21181))
* **records:** wait out a brief store lock when a read looks up its collection ([#3753](https://github.com/substrate-systems/evermatter/issues/3753)) ([5fe3851](https://github.com/substrate-systems/evermatter/commit/5fe385157bc99836be2b3ac38d944c7f2f490a76))
* **saves:** let saves through on a busy service and say what to send next ([#3757](https://github.com/substrate-systems/evermatter/issues/3757)) ([fd0cf9a](https://github.com/substrate-systems/evermatter/commit/fd0cf9a61b552483738b80f5a34c24e4281b8a23))
* **saves:** mark advice that a closed collector strands, and bound the rebuilds of an always-failing delta ([#3764](https://github.com/substrate-systems/evermatter/issues/3764)) ([b4500d4](https://github.com/substrate-systems/evermatter/commit/b4500d433e135efe9b906f2d6725513832e6de4e))
* **store:** ask the store, not the disk, before a manifest save or a page backfill ([#3749](https://github.com/substrate-systems/evermatter/issues/3749)) ([6c9dc33](https://github.com/substrate-systems/evermatter/commit/6c9dc330a9dbeaf0774567d40de9de2eee55fe32))
* **store:** read a just-saved page by its id while derivation catches up ([#3752](https://github.com/substrate-systems/evermatter/issues/3752)) ([4ac1e35](https://github.com/substrate-systems/evermatter/commit/4ac1e35aea978182fcfed7fbaea5d93a48fd7537))
* **store:** stop saves waiting on resolver rebuilds and re-derive passes ([#3769](https://github.com/substrate-systems/evermatter/issues/3769)) ([c274e60](https://github.com/substrate-systems/evermatter/commit/c274e603a91b37bb01a4ede723d4318382e69609))
* **writes:** refuse a save its own arguments condemn before it waits, on every path ([#3737](https://github.com/substrate-systems/evermatter/issues/3737)) ([380fd32](https://github.com/substrate-systems/evermatter/commit/380fd325cd58d11c8bea1a8e67c7a95961ee2992))


### Performance

* **saves:** work out a save's follow-up advice after it commits ([#3671](https://github.com/substrate-systems/evermatter/issues/3671)) ([8c742ea](https://github.com/substrate-systems/evermatter/commit/8c742ea69cd706a49be8e0b75baac5b23803ac31))


## [0.227.0](https://github.com/substrate-systems/evermatter/compare/v0.226.0...v0.227.0) (2026-12-05)


### What's new

- **The recall check follows each upgrade**

  After each upgrade\, the check that your memory still answers questions moves to the new version by itself\, and the health check says so while it still watches an older one\.

- **Keep saving after an upgrade**

  You can keep saving notes while Evermatter finishes warming up after a managed upgrade\.

- **Long records read in pages that fit**

  Your assistant reads long lists of records in smaller replies\, leaves out only text marked as long unless asked\, and reads huge records in pieces\.

- **Subtitle files and more phone media**

  Subtitle files you save are now searchable with their times\, and voice recordings\, videos and photos in more phone formats are read like the rest\.

- **Refreshed lists keep details you added**

  When your assistant refreshes a list from a newer export\, details you added that the export does not hold now stay\, and files you brought in from a folder can fill a list too\.

- **Saving a file asks what it is right away**

  When your assistant saves a file without saying what kind of material it is\, it now hears so at once with the choices\, instead of waiting minutes for an unclear answer\.

- **Hidden pages stay out of links and connections**

  Apps limited to part of your memory no longer see how often relation names recur\, which could reveal hidden pages\, and on new storage they see links and connections without your hidden pages\.

- **Kept saves can be tried again**

  When Evermatter keeps a refused save\, your assistant can try it again with a correction and tell you about failed saves in later replies\.


### Features

* **cloud:** restore, export and import through a platform executor ([#3699](https://github.com/substrate-systems/evermatter/issues/3699)) ([f9bc7da](https://github.com/substrate-systems/evermatter/commit/f9bc7da0729556983639b68c9921b2a1bcfd9c0e))
* **cloud:** run cellctl under a narrower seccomp profile when the operator enables it ([#3714](https://github.com/substrate-systems/evermatter/issues/3714)) ([2a9ffaa](https://github.com/substrate-systems/evermatter/commit/2a9ffaa706d957c3e7744f0c9e456f70470630ac))
* **identity:** match every stored reference in the stored spelling ([#3623](https://github.com/substrate-systems/evermatter/issues/3623)) ([4088f31](https://github.com/substrate-systems/evermatter/commit/4088f316368aa142e64305cada21431c4bd1b88b))
* keep refused saves for an authorized retry ([#3673](https://github.com/substrate-systems/evermatter/issues/3673)) ([b3bd7a0](https://github.com/substrate-systems/evermatter/commit/b3bd7a07581ddcd6ae32b43685ff27e9f8d5b881))
* **media:** make subtitle files and more phone recordings searchable ([#3707](https://github.com/substrate-systems/evermatter/issues/3707)) ([91c9eb8](https://github.com/substrate-systems/evermatter/commit/91c9eb8d42f1f4d4c7e2854dc4b9985919944863))
* **records:** keep query replies within the MCP byte budget ([#3589](https://github.com/substrate-systems/evermatter/issues/3589)) ([02e343d](https://github.com/substrate-systems/evermatter/commit/02e343d513b25744b09c7288689b1dea8d90d8a4))
* **store:** read a restricted caller's graph, unit and inbound rows from the released views ([#3696](https://github.com/substrate-systems/evermatter/issues/3696)) ([63b4241](https://github.com/substrate-systems/evermatter/commit/63b4241951e3e8fdb685b533ecef26daa16a38a5))
* **upgrade:** move the recall canary to each new release ([#3730](https://github.com/substrate-systems/evermatter/issues/3730)) ([addeb22](https://github.com/substrate-systems/evermatter/commit/addeb22700853be82efae0d2b1191d684eab0c67))
* **vocabulary:** name the domain tie as the next step after a promotion ([#3706](https://github.com/substrate-systems/evermatter/issues/3706)) ([ed0a3ec](https://github.com/substrate-systems/evermatter/commit/ed0a3ecf5ec007705f3951bf25649eb82ff45f9e))


### Bug Fixes

* **bench:** keep the vault outcome suite running against a live-shaped vault ([#3728](https://github.com/substrate-systems/evermatter/issues/3728)) ([543192a](https://github.com/substrate-systems/evermatter/commit/543192a6e08e5bdd917309d50637a4244e852a8d))
* **capture:** refuse a source with no kind before it waits for the store ([#3705](https://github.com/substrate-systems/evermatter/issues/3705)) ([2b37ed0](https://github.com/substrate-systems/evermatter/commit/2b37ed06c656cd1c386393646679109b7f301864))
* **index:** let Cloud search indexing finish after new pages ([#3704](https://github.com/substrate-systems/evermatter/issues/3704)) ([cb85ab7](https://github.com/substrate-systems/evermatter/commit/cb85ab7e6b80c3bb25192b8e94572cab5e7c6b9d))
* **recall:** say why the final guard withheld the task context ([#3718](https://github.com/substrate-systems/evermatter/issues/3718)) ([5cc1051](https://github.com/substrate-systems/evermatter/commit/5cc105165b997047e9b311f8ab82ddbc5dec7dca))
* **records:** keep what a newer export does not state ([#3713](https://github.com/substrate-systems/evermatter/issues/3713)) ([d798a21](https://github.com/substrate-systems/evermatter/commit/d798a210254957755856504c35dfbe4f3fcdba22))
* turn main green after the protected executor merge ([#3717](https://github.com/substrate-systems/evermatter/issues/3717)) ([90208d1](https://github.com/substrate-systems/evermatter/commit/90208d140d591c583a7a0dd764a3de45fd516fde))
* **upgrade:** queue saves during the promoted worker's warm-up and carry the standby's inventory ([#3720](https://github.com/substrate-systems/evermatter/issues/3720)) ([6cb385d](https://github.com/substrate-systems/evermatter/commit/6cb385d553e837e7fc7f7200b0311929f2709351))


## [0.226.0](https://github.com/substrate-systems/evermatter/compare/v0.225.0...v0.226.0) (2026-12-05)


### What's new

- **Faster file checks after a restart**

  After a restart\, repeated checks for file references can finish sooner while Evermatter recovers in the background\.

- **Vocabulary for each subject**

  Your assistant can keep terms tied to the subjects they belong to and see those terms again when you return to the subject\.

- **Edited photos stay in a note\'s photo list**

  When a photo\'s details change outside Evermatter\, your assistant still sees that photo when it reads a note that shows it\, instead of missing it for a while\.

- **Upgrades protect search availability**

  An upgrade leaves the current service running when background search work would delay a safe switch\.

- **See the photos a page links**

  When your assistant reads one of your notes\, it now sees the label and file of each photo that note shows\, so it can open them where pictures can be shown\.

- **A save you just made is not lost**

  Checking a save right after you make it no longer reports it as missing when the service is busy\: you get the save\, or a request to try again shortly\.

- **Review new heading meanings**

  Evermatter previews the effect of new heading meanings before you save them and lets you mark an earlier decision as replaced\.

- **Moving to new storage rebuilds note IDs**

  Moving a vault to the new storage no longer stops when its record of note IDs and earlier note names is missing or out of date\; it rebuilds that record from your notes\.

- **Import and access setup work on new storage**

  On a vault moved to the new storage\, importing a folder\, setting folder access and checking relations run from the terminal\, and some other commands say what to use instead\.

- **Hidden pages stay hidden**

  After your vault\'s storage upgrade\, checking access to a page you cannot see gives the same answer as for a missing page\.


### Features

* **ocr:** read every picture with one configured model list on personal installs ([#3687](https://github.com/substrate-systems/evermatter/issues/3687)) ([d23f494](https://github.com/substrate-systems/evermatter/commit/d23f4946d31869a2cba9532352bd77314eb7d90d))
* **read:** list the photos a note links when a page is read ([#3689](https://github.com/substrate-systems/evermatter/issues/3689)) ([f87db25](https://github.com/substrate-systems/evermatter/commit/f87db25ba926cc9788487647955eed43e0933da9))
* **records:** answer import status and previews during a writer takeover ([#3694](https://github.com/substrate-systems/evermatter/issues/3694)) ([90595f5](https://github.com/substrate-systems/evermatter/commit/90595f537f320848477971296ad2e19209b31299))
* **records:** answer store reads during a job or a writer takeover ([#3675](https://github.com/substrate-systems/evermatter/issues/3675)) ([b83e64f](https://github.com/substrate-systems/evermatter/commit/b83e64f64b68c2352662901d5e407b6388b3b221))
* **vocabulary:** review new heading meanings before saving ([#3679](https://github.com/substrate-systems/evermatter/issues/3679)) ([7fcc4f0](https://github.com/substrate-systems/evermatter/commit/7fcc4f05724c740102f0392e526adea3791292d1))
* **vocabulary:** tie promoted terms to the domains they belong to ([#3688](https://github.com/substrate-systems/evermatter/issues/3688)) ([8a2df01](https://github.com/substrate-systems/evermatter/commit/8a2df0165ca1c5f212280d98e76754c04ba14102))


### Bug Fixes

* **cloud:** recover encrypted volumes after reattachment ([#3612](https://github.com/substrate-systems/evermatter/issues/3612)) ([9a9b3b1](https://github.com/substrate-systems/evermatter/commit/9a9b3b1d3005da5b6cf0d09a07ac250b4160a099))
* **egress:** serve repeated file checks sooner after startup ([#3601](https://github.com/substrate-systems/evermatter/issues/3601)) ([87f2193](https://github.com/substrate-systems/evermatter/commit/87f2193122cf6e2b1ff46a5b3c29b0cd8b4ce651))
* **intake:** stop a slow host from reporting a just-made save as missing ([#3683](https://github.com/substrate-systems/evermatter/issues/3683)) ([52f5e99](https://github.com/substrate-systems/evermatter/commit/52f5e996623c53134d913d306b196cb60b0b8f52))
* **read:** keep a photo edited elsewhere in a note's photo list ([#3697](https://github.com/substrate-systems/evermatter/issues/3697)) ([b3d7f20](https://github.com/substrate-systems/evermatter/commit/b3d7f2046faec6152ebdf7d3aeb7f3439bf37ec4))
* **read:** tighten the photo list a note read and a hit carry ([#3691](https://github.com/substrate-systems/evermatter/issues/3691)) ([915762f](https://github.com/substrate-systems/evermatter/commit/915762f699bdd9eb8db9ae5c18c70acee1f44685))
* **store:** keep withheld pages out of reader responses ([#3606](https://github.com/substrate-systems/evermatter/issues/3606)) ([3ab9455](https://github.com/substrate-systems/evermatter/commit/3ab9455f8ffd7e37b837f2ab6063a63cf290cbf7))
* **store:** migrate past a stale reference index and serve terminal commands on a store-mode vault ([#3680](https://github.com/substrate-systems/evermatter/issues/3680)) ([f2a3833](https://github.com/substrate-systems/evermatter/commit/f2a3833bef608ab825e19889f99185b90bf68746))
* **upgrade:** keep the worker serving while search repair runs ([#3654](https://github.com/substrate-systems/evermatter/issues/3654)) ([d0f7560](https://github.com/substrate-systems/evermatter/commit/d0f756092644af34e8c9cfe162ec11cf43baca84))
* **upgrade:** queue saves until the catalogue warm-up finishes ([#3655](https://github.com/substrate-systems/evermatter/issues/3655)) ([f942e71](https://github.com/substrate-systems/evermatter/commit/f942e716aa266009f44499ec784a100e5ff90840))


### Performance

* **recall:** render manifest views once and read named categories first when cheaper ([#3690](https://github.com/substrate-systems/evermatter/issues/3690)) ([462a092](https://github.com/substrate-systems/evermatter/commit/462a0923d5ed3aaf86750af6937e5d45eb3d67f8))


## [0.225.0](https://github.com/substrate-systems/evermatter/compare/v0.224.0...v0.225.0) (2026-12-04)


### What's new

- **Waiting saves name their row**

  When a record save had to wait and then finished\, your assistant now tells you which row and collection it saved\, as it does for a save that finishes straight away\.

- **Lookups answer while a save runs**

  Most lookups of your records and plans now answer while a long save or maintenance job runs\, though a lookup over a very large plan may now ask you to narrow it\.

- **Saves finish beside private records**

  Your assistant can save a note even when it encounters a private record or summary it cannot read\.

- **Later saves keep moving**

  When repeated errors prevent Evermatter from checking an earlier save\, it reports the failure and continues with the next save\.


### Features

* **cloud:** admit only qualified cell workloads ([#3678](https://github.com/substrate-systems/evermatter/issues/3678)) ([6895fa3](https://github.com/substrate-systems/evermatter/commit/6895fa3e73f22f796f5b17c67a0e877386aa4428))
* **records:** serve owner reads from the last commit beside the store thread ([#3585](https://github.com/substrate-systems/evermatter/issues/3585)) ([bd670cf](https://github.com/substrate-systems/evermatter/commit/bd670cf45ba6dd40ed042e1968fb32399ae9ddbf))


### Bug Fixes

* keep saves working beside withheld collection pages ([#3669](https://github.com/substrate-systems/evermatter/issues/3669)) ([9ebd05f](https://github.com/substrate-systems/evermatter/commit/9ebd05f14c87fc685494445231a0753026d8c49f))
* keep the save queue moving after lookup errors ([#3665](https://github.com/substrate-systems/evermatter/issues/3665)) ([fc5fea9](https://github.com/substrate-systems/evermatter/commit/fc5fea9bb3b34c230ec3f2ff4302b1df9360a7b2))
* preserve foreground priority and pair served-save load measurements ([#3672](https://github.com/substrate-systems/evermatter/issues/3672)) ([8304bed](https://github.com/substrate-systems/evermatter/commit/8304bed7dd20d5e1fb2ec146b1b6598530431f87))
* **records:** answer reads while the store's writer takeover stays pending ([#3676](https://github.com/substrate-systems/evermatter/issues/3676)) ([6898cbc](https://github.com/substrate-systems/evermatter/commit/6898cbce8e015333fb1a523830aa1986dd2491e6))
* **records:** lead a queued save's receipt with its row and collection ([#3677](https://github.com/substrate-systems/evermatter/issues/3677)) ([5ce6ade](https://github.com/substrate-systems/evermatter/commit/5ce6ade9044688402ce5c606574643d22dd56d3c))


## [0.224.0](https://github.com/substrate-systems/evermatter/compare/v0.223.0...v0.224.0) (2026-12-03)


### What's new

- **New categories act and undo like built\-in ones**

  A person type\, decision type or other category your assistant adds now behaves like the built\-in one it extends\, and any category it adds can be undone in one step\.


### Features

* **vocabulary:** promoted entity types and categories act like shipped ones and revert in one call ([#3595](https://github.com/substrate-systems/evermatter/issues/3595)) ([b1f3335](https://github.com/substrate-systems/evermatter/commit/b1f3335f573c8f27c56fcffc43db13a2d120820a))


### Bug Fixes

* **vocabulary:** read deprecated dimensions ([#3663](https://github.com/substrate-systems/evermatter/issues/3663)) ([ecdb20f](https://github.com/substrate-systems/evermatter/commit/ecdb20f8c6bb34bdbaf058799a905f99ea664212))


## [0.223.0](https://github.com/substrate-systems/evermatter/compare/v0.222.0...v0.223.0) (2026-12-03)


### What's new

- **Links between notes now say how they relate**

  Your assistant now names how two notes or people relate instead of saving a bare link\, keeps a loose link in the text\, and records relations you mention in passing\, like who is married to whom\.

- **More photos have searchable dates**

  Date search can use more photo timestamps and shows when an undated picture matches by the day it was saved\.

- **Use your backup settings for updates**

  Unattended updates can use the backup settings you provide when you start them\.

- **Limited connectors save again**

  A connector that you limited to part of your memory now saves new notes again\, even when your memory holds a summary that the connector may not see\.

- **Observations keep working on a page**

  Adding an observation to a page that your assistant has already tidied no longer gets refused\, and a save that was refused now reports the real reason instead of an unknown outcome\.

  If a page still refuses observations after the update, ask your assistant to reconcile your memory.


### Features

* **cloud:** let selected cells run face search ([#3649](https://github.com/substrate-systems/evermatter/issues/3649)) ([1df0638](https://github.com/substrate-systems/evermatter/commit/1df06388c8fcf807da94c3c9bc3ed96156e43804))
* **media:** search more photos by capture or saved day ([#3648](https://github.com/substrate-systems/evermatter/issues/3648)) ([96a5204](https://github.com/substrate-systems/evermatter/commit/96a520482b785fb3454f6e49ec399d4cbc63f8bf))
* **relations:** name every authored relation; weak relations take a reviewed preview ([#3507](https://github.com/substrate-systems/evermatter/issues/3507)) ([6161007](https://github.com/substrate-systems/evermatter/commit/6161007265038857d40e228521fd36cb9200b8bb))


### Bug Fixes

* **governance:** restricted saves no longer fail on a hidden summary ([#3638](https://github.com/substrate-systems/evermatter/issues/3638)) ([3ea68d4](https://github.com/substrate-systems/evermatter/commit/3ea68d42c1b47524d5033b637c08e77d905b2933))
* keep observations working after anchoring and report a refusal that follows a slow attempt ([#3596](https://github.com/substrate-systems/evermatter/issues/3596)) ([216a16e](https://github.com/substrate-systems/evermatter/commit/216a16ecd6ff3b6f432ab664b2d149e2a82d5d49))
* skip identity lookup on pages without an owner mark ([#3652](https://github.com/substrate-systems/evermatter/issues/3652)) ([ee6f502](https://github.com/substrate-systems/evermatter/commit/ee6f502100a2d27725d2e716b324d33ba8756f85))
* **upgrade:** accept backup settings from the invoking shell ([#3633](https://github.com/substrate-systems/evermatter/issues/3633)) ([f988a39](https://github.com/substrate-systems/evermatter/commit/f988a39c8df83a926effb5185b70f5a869bc279a))


### Performance

* list backup locks by prefix in parallel ([#3645](https://github.com/substrate-systems/evermatter/issues/3645)) ([802ee5b](https://github.com/substrate-systems/evermatter/commit/802ee5b73d4c84b78389475fc4790f8bb3466786))
* **store:** move save filtering and corpus rebuilds off the store thread ([#3636](https://github.com/substrate-systems/evermatter/issues/3636)) ([26dc48c](https://github.com/substrate-systems/evermatter/commit/26dc48c7c02d4e51c97a9751bd4be688c7ff5862))


## [0.222.0](https://github.com/substrate-systems/evermatter/compare/v0.221.1...v0.222.0) (2026-12-03)


### What's new

- **Backup expiry in deletion records**

  A deleted Cloud workspace\'s record shows when its backups are expected to expire\.

- **Large mailbox imports start filing sooner**

  Large mailbox imports spend less time preparing messages before filing begins\.

- **Less work after an update**

  After an update\, Evermatter skips rebuilding an unused search index when it resumes indexing work from the previous version\.


### Features

* **cloud:** let gateway proofs authenticate cell requests ([#3618](https://github.com/substrate-systems/evermatter/issues/3618)) ([0ccec7a](https://github.com/substrate-systems/evermatter/commit/0ccec7a58e78e9906321da9caa5845e6cd08c682))
* **cloud:** record when deleted backups should expire ([#3637](https://github.com/substrate-systems/evermatter/issues/3637)) ([41bced3](https://github.com/substrate-systems/evermatter/commit/41bced3378ac117940178ab48c79a0612a11cec2))


### Bug Fixes

* **search:** skip duplicate search rebuilds during receipt replay ([#3608](https://github.com/substrate-systems/evermatter/issues/3608)) ([025e741](https://github.com/substrate-systems/evermatter/commit/025e74161d3211b770330f63b1191cf729664535))


### Performance

* **import:** start filing large mailboxes sooner ([#3635](https://github.com/substrate-systems/evermatter/issues/3635)) ([4861c2f](https://github.com/substrate-systems/evermatter/commit/4861c2f444c56c2f09c158f62242bbe93d4f05ad))


## [0.221.1](https://github.com/substrate-systems/evermatter/compare/v0.221.0...v0.221.1) (2026-12-03)


### What's new

- **The right place to read plans**

  When memory finds a planning collection\, it points your assistant to its plan items\.

- **Picture processing skips generic labels**

  New picture processing reads text from the image and stops adding generic labels that could make unrelated pictures show up in search\.

- **Topic briefs report time limits**

  When a topic brief runs out of time while looking up its subject\, it tells your assistant what could not finish\.


### Bug Fixes

* **media:** retire legacy picture captions and tags ([#3629](https://github.com/substrate-systems/evermatter/issues/3629)) ([10a3ec1](https://github.com/substrate-systems/evermatter/commit/10a3ec19eb4f83230218c7939aaefe0c714e270b))
* **recall:** report when a topic brief runs out of time ([#3609](https://github.com/substrate-systems/evermatter/issues/3609)) ([f4ff997](https://github.com/substrate-systems/evermatter/commit/f4ff9979db5b3ab53dcef1909905a9cd4e9a0f5b))
* **recall:** route Planning leads to the right query ([#3632](https://github.com/substrate-systems/evermatter/issues/3632)) ([bd1b685](https://github.com/substrate-systems/evermatter/commit/bd1b68507b767fbd1bd3e4d3b3e7fa7ab96e1464))
* **release:** reuse caches from successful runs only ([#3628](https://github.com/substrate-systems/evermatter/issues/3628)) ([a198f7d](https://github.com/substrate-systems/evermatter/commit/a198f7d0b59804c2e5364adbad900b94c8288dc2))


## [0.221.0](https://github.com/substrate-systems/evermatter/compare/v0.220.0...v0.221.0) (2026-12-03)


### What's new

- **Evermatter stays up while it saves**

  Evermatter no longer stops without warning when it tidies its saved data at the same moment as an export\, an update or a restart\.

- **Busy saves report mistakes at once**

  When Evermatter is busy\, a save with invalid arguments gets an error explaining what to change before it enters the queue\.

- **Very large running totals**

  Evermatter tells you when a running total is too large to calculate\.

- **Upload retries keep their place**

  When an upload waits for a storage check\, a smaller upload can go through without making the first upload wait for the same check again\.

- **Saves finish faster on large vaults**

  Saving a note in a large vault now spends less time checking how your tags are used across your pages\.

- **Keep context when time runs out**

  When your assistant runs out of time gathering context\, it can show what it found and say which part it left out\.

- **Records report unreadable items**

  Records now tell you when a file you have access to is too large and would otherwise be skipped in your own collection\.


### Features

* **cloud:** extend locks on current Cloud backups ([#3605](https://github.com/substrate-systems/evermatter/issues/3605)) ([a12133d](https://github.com/substrate-systems/evermatter/commit/a12133d4e63dd30f61dc5b136c75aa1ad557aea1))
* **cloud:** run cell backup and restore through subcommands ([#3610](https://github.com/substrate-systems/evermatter/issues/3610)) ([291fca8](https://github.com/substrate-systems/evermatter/commit/291fca84afecf4303c8f2afb42d57da61a8e7dfa))


### Bug Fixes

* **cloud:** check restore space and exercise deploy-tier Jobs ([#3599](https://github.com/substrate-systems/evermatter/issues/3599)) ([2868f8d](https://github.com/substrate-systems/evermatter/commit/2868f8d9c01794d7d26990cced18cd4b1e13bdae))
* **cloud:** repair three test breaks that keep main red ([#3624](https://github.com/substrate-systems/evermatter/issues/3624)) ([ed3083b](https://github.com/substrate-systems/evermatter/commit/ed3083b40696c2993f8946a9d6a72753aa6b1862))
* **intake:** refuse mistakes in a busy save before it queues ([#3577](https://github.com/substrate-systems/evermatter/issues/3577)) ([b29f040](https://github.com/substrate-systems/evermatter/commit/b29f040ee4e9f6b644d40005bdc757c7b7a6d535))
* **recall:** keep found context when optional work times out ([#3603](https://github.com/substrate-systems/evermatter/issues/3603)) ([04c5543](https://github.com/substrate-systems/evermatter/commit/04c55436b78584acb7c94f615270cef9fa01d1fe))
* **recall:** report unsupported running totals as unavailable ([#3615](https://github.com/substrate-systems/evermatter/issues/3615)) ([f6f0c30](https://github.com/substrate-systems/evermatter/commit/f6f0c30464c58d4e2804b04663d1aba44d3eae4b))
* **records:** report oversized item files to collection owners ([#3597](https://github.com/substrate-systems/evermatter/issues/3597)) ([3d78b11](https://github.com/substrate-systems/evermatter/commit/3d78b1138ac23f10a2d535c4bdddffff6c647672))
* **store:** stop the WAL checkpoint reading a writer another thread closes ([#3626](https://github.com/substrate-systems/evermatter/issues/3626)) ([d9c8832](https://github.com/substrate-systems/evermatter/commit/d9c8832874f9d881592993d130b9c592309b70e4))
* **upload:** keep the count for the upload that retried ([#3611](https://github.com/substrate-systems/evermatter/issues/3611)) ([c8e662a](https://github.com/substrate-systems/evermatter/commit/c8e662a64997398b4e83f020e1871a860af5b9d2))


### Performance

* **advice:** stop saves paying a store decision per tagged page ([#3625](https://github.com/substrate-systems/evermatter/issues/3625)) ([1a46511](https://github.com/substrate-systems/evermatter/commit/1a46511bead9821f214bbcbf5208aeea2526c692))
* measure served save time on the store thread ([#3602](https://github.com/substrate-systems/evermatter/issues/3602)) ([8304eb4](https://github.com/substrate-systems/evermatter/commit/8304eb4a2aaabf93743f6f5f0fd2148c2140ae01))


## [0.220.0](https://github.com/substrate-systems/evermatter/compare/v0.219.0...v0.220.0) (2026-12-02)


### What's new

- **Clearer errors for page headers**

  Evermatter tells you when the first line of a page header uses an unsupported line ending\, so you can fix it and try again\.

- **Check file size before uploading**

  Your assistant can check whether a file fits in your media storage before it sends the file\.


### Features

* **store:** build the admitted view, governed page views and store reader guard ([#3561](https://github.com/substrate-systems/evermatter/issues/3561)) ([ff69632](https://github.com/substrate-systems/evermatter/commit/ff696320053031efa1dc296ff5e4954a7567e181))


### Bug Fixes

* **governance:** recognise page headers in custody and bridge checks ([#3598](https://github.com/substrate-systems/evermatter/issues/3598)) ([4b6a7c4](https://github.com/substrate-systems/evermatter/commit/4b6a7c4530a866d149fceb3e644929edd0dc04ba))
* **uploads:** check the media allowance before sending a file ([#3384](https://github.com/substrate-systems/evermatter/issues/3384)) ([6092b57](https://github.com/substrate-systems/evermatter/commit/6092b57d5b609495609584a8f8d0340bddea5268))


## [0.219.0](https://github.com/substrate-systems/evermatter/compare/v0.218.0...v0.219.0) (2026-12-02)


### What's new

- **Find notes that mention an entity**

  When a note names an entity without a link\, Evermatter can show that mention beside the links to it\. Text read from pictures and recordings is left out\, and you can turn it off for one entity\.

- **Cut searches say time ran out**

  When a search stops at its time limit\, your assistant now says that time ran out instead of saying a search method failed\, so it knows that trying again can help\.

- **Evermatter knows which page is you**

  Mark your own page once\, and your assistant links the people you mention to you\, as friend\, family or colleague\, and keeps when each relationship started or ended\.


### Features

* **graph:** connect notes to the Entities they name ([#3481](https://github.com/substrate-systems/evermatter/issues/3481)) ([e86c471](https://github.com/substrate-systems/evermatter/commit/e86c471dd06627fc99d3524885a327a3864f33fa))
* **owner:** know the owner's own page and link people to it ([#3493](https://github.com/substrate-systems/evermatter/issues/3493)) ([14841a9](https://github.com/substrate-systems/evermatter/commit/14841a9f7011e1c1c5f05d902140cc7cdbbf23b1))


### Bug Fixes

* **search:** keep optional lanes optional at the deadline and say when time ran out ([#3583](https://github.com/substrate-systems/evermatter/issues/3583)) ([dd164d3](https://github.com/substrate-systems/evermatter/commit/dd164d35bbf3ca7d3cadde1977a5185b18d14a10))


### Performance

* **media:** keep the allowance check and idle ledger writes out of the offload scan's per-original hold ([#3590](https://github.com/substrate-systems/evermatter/issues/3590)) ([6af436f](https://github.com/substrate-systems/evermatter/commit/6af436f1e8f3bf753bc8ab9a724fe8f8579b5b8e))


## [0.218.0](https://github.com/substrate-systems/evermatter/compare/v0.217.0...v0.218.0) (2026-12-02)


### What's new

- **Record links find their pages**

  A record link that gives a page\'s location now finds that page in a large memory too\, and a link that cannot be checked yet says so instead of calling the page missing\.

- **New note types work like built\-in ones**

  A note type your assistant adds now behaves like a built\-in one\: its notes get the right fields and sections\, and they show up in your notes index\.

- **Save a video from a link**

  You can now save the video behind a link to your memory from your own computer\, with its original\, its web address\, its date and the creator\'s captions\.

- **See which skills were offered and opened**

  The usage report now lists which of your skills were offered to your assistant and which were opened afterwards\, including the skills that those skills link\.

- **Assistants find a relative you name by role**

  Saying \"my mother\" or \"minu ema\" now brings up the page for that relative\, as long as the page says how that person is related to you\.

- **Slow recalls keep what they found**

  When your assistant\'s memory search runs out of time\, it now keeps the pages it already found and asks your assistant to fetch the rest\, instead of giving a generic reminder\.

- **Searches stop at their time limit**

  A search whose page ranking is slow to read now stops at its time limit and says it ran out of time\, so your assistant can narrow it or try again\.


### Features

* **bench:** replay every production failure from one admitted set ([#3559](https://github.com/substrate-systems/evermatter/issues/3559)) ([43a8b29](https://github.com/substrate-systems/evermatter/commit/43a8b29699081374e0a5245a22d41d3ccdfe90bc))
* **cloud:** bind break-glass to one cell, for exec only, and end each opening within the hour ([#3586](https://github.com/substrate-systems/evermatter/issues/3586)) ([883e71e](https://github.com/substrate-systems/evermatter/commit/883e71e13a8b8fb36b30239a83f634168c037e06))
* **cloud:** give deleted cells a key-expiry date they can rely on ([#3567](https://github.com/substrate-systems/evermatter/issues/3567)) ([e57d78e](https://github.com/substrate-systems/evermatter/commit/e57d78e19616a5b8e410fa1e1c691adb6fe3b5c5))
* **cloud:** let every cell verify gateway proofs and operation grants ([#3550](https://github.com/substrate-systems/evermatter/issues/3550)) ([644ce2a](https://github.com/substrate-systems/evermatter/commit/644ce2aea1ad74d14f32076411b12d1c67abb9f3))
* **cloud:** report each cell node's swap and core-dump state ([#3551](https://github.com/substrate-systems/evermatter/issues/3551)) ([38975aa](https://github.com/substrate-systems/evermatter/commit/38975aae70b81704cc6186ee8e5ab6a88501faa9))
* **links:** find record-linked pages on large vaults and report link health ([#3505](https://github.com/substrate-systems/evermatter/issues/3505)) ([9830088](https://github.com/substrate-systems/evermatter/commit/9830088020601263e24c909ae3c14c83ef67c29d))
* **recall:** find relatives named by role, and keep found context when time runs out ([#3492](https://github.com/substrate-systems/evermatter/issues/3492)) ([dd2fa41](https://github.com/substrate-systems/evermatter/commit/dd2fa4169aeed26f33d28cae6476006b1e018961))
* Save the media behind a link from the command line ([#3574](https://github.com/substrate-systems/evermatter/issues/3574)) ([02ff18e](https://github.com/substrate-systems/evermatter/commit/02ff18e1b2e706c65ea3ceed416fea6f8ed89524))
* **served-context:** show which catalogue skills were offered and opened ([#3568](https://github.com/substrate-systems/evermatter/issues/3568)) ([3acec90](https://github.com/substrate-systems/evermatter/commit/3acec9063f1a056aaff05ba7de16e56f2b1ff733))
* **vocabulary:** promoted note types work like shipped ones ([#3544](https://github.com/substrate-systems/evermatter/issues/3544)) ([f551845](https://github.com/substrate-systems/evermatter/commit/f551845f5ecfd77bb3e43425e360e4eb8adad5e0))


### Bug Fixes

* **bench:** seed the learning instruction only for the Claude Code actors ([#3569](https://github.com/substrate-systems/evermatter/issues/3569)) ([3c9b719](https://github.com/substrate-systems/evermatter/commit/3c9b719aa0613198e27133530aecd16d7dc76964))
* **bench:** tie a fix line to its admission line's client ([#3578](https://github.com/substrate-systems/evermatter/issues/3578)) ([0b4885c](https://github.com/substrate-systems/evermatter/commit/0b4885cd4af98c71d3b44299841d27333a6a5228))
* **cloud:** let the deploy tier admit cellctl's Jobs and cell creates ([#3571](https://github.com/substrate-systems/evermatter/issues/3571)) ([f57c66c](https://github.com/substrate-systems/evermatter/commit/f57c66cf048180383809c034328f24732d56924e))
* **recall:** end search reads at the request deadline and decide task context's pages together ([#3509](https://github.com/substrate-systems/evermatter/issues/3509)) ([e8a4110](https://github.com/substrate-systems/evermatter/commit/e8a41100de38c929be3e25b1248bfc0758814fae))
* **recall:** stop retrying a store page too large to embed ([#3576](https://github.com/substrate-systems/evermatter/issues/3576)) ([afa38d9](https://github.com/substrate-systems/evermatter/commit/afa38d9b82d5475b40032c6bb5c838ef25df4605))
* Register the link save and Source lookup in the command catalogs ([#3582](https://github.com/substrate-systems/evermatter/issues/3582)) ([a1da405](https://github.com/substrate-systems/evermatter/commit/a1da4051555eb28a58b9029094bf59cf8ba2e75f))
* **search:** stop the older path's queries at the deadline and name cut widenings ([#3572](https://github.com/substrate-systems/evermatter/issues/3572)) ([59ad74f](https://github.com/substrate-systems/evermatter/commit/59ad74fb61fb725ad98fc96c6372204d1789967b))


### Performance

* **records:** read each file-mode item once and close four access-check edges ([#3562](https://github.com/substrate-systems/evermatter/issues/3562)) ([69dbd04](https://github.com/substrate-systems/evermatter/commit/69dbd04c34bf4935b11bc90216554167b05a2335))
* **release:** reuse the FFmpeg and PyAV build between releases ([#3548](https://github.com/substrate-systems/evermatter/issues/3548)) ([2c65581](https://github.com/substrate-systems/evermatter/commit/2c655816fb123194c51d35fe92c481add1436553))


## [0.217.0](https://github.com/substrate-systems/evermatter/compare/v0.216.0...v0.217.0) (2026-12-02)


### What's new

- **Older Markdown files become searchable**

  Markdown files that you saved with an earlier version\, and that search could not read\, can now be repaired so that the words inside them show up in search\.

- **Records keep answering during maintenance**

  Your records and saves keep answering while Evermatter runs maintenance in the background\, and a request to stop that maintenance is answered at once\.

- **Media processing no longer stalls**

  Videos and other media now finish their background work\, such as saving the picture frames of a video\, instead of waiting behind jobs that kept failing\.

- **Saves no longer wait behind upkeep**

  Saving a note\, a record or a file no longer waits while Evermatter counts media space in the background or checks a new page for duplicates\.

- **Shared notes keep records in the right hands**

  When you share notes by rules\, your own record collections stay visible to you\, and people you share with no longer see record items or links that your rules hide from them\.

- **Draft skills are not offered**

  A skill whose status is draft or archived is no longer offered\, and your assistant tells you which steps of a skill it skipped\.

- **Recall finds your notes by meaning again**

  When your notes live in Evermatter\'s own store on your computer\, recall can again find a note by what it means\, not only its words\, and it no longer slows down now and then\.

- **Your assistant sees current records**

  When you ask about a list or log you keep\, your assistant now sees its newest entries straight away\, instead of answering from memory and checking afterwards\.


### Features

* **cloud:** alert when a cell backup's lock falls short of the margin ([#3552](https://github.com/substrate-systems/evermatter/issues/3552)) ([6b47643](https://github.com/substrate-systems/evermatter/commit/6b47643c60c7d8bd72014d0e4562a7ba7ba241b2))
* **cloud:** let K3s carry pod traffic over flannel WireGuard, off by default ([#3528](https://github.com/substrate-systems/evermatter/issues/3528)) ([3e5e885](https://github.com/substrate-systems/evermatter/commit/3e5e88572fd583aec4644ddd3a537d583e045874))
* **cloud:** run the key custodian from its own image ([#3541](https://github.com/substrate-systems/evermatter/issues/3541)) ([f4eb757](https://github.com/substrate-systems/evermatter/commit/f4eb757e5c83c684eb95d38cda446563a3d91417))
* **identity:** read note identity and memory references under both the exomem and evermatter names ([#3526](https://github.com/substrate-systems/evermatter/issues/3526)) ([7277e7c](https://github.com/substrate-systems/evermatter/commit/7277e7c3fee6a0b71a08116d61d13613efe91ff5))
* **recall:** show the current rows of Records collections a turn reaches ([#3494](https://github.com/substrate-systems/evermatter/issues/3494)) ([bac67a4](https://github.com/substrate-systems/evermatter/commit/bac67a4f7f53d146e552fd044ad4db73119f4319))


### Bug Fixes

* **episodes:** list what the person stated in session recaps ([#3549](https://github.com/substrate-systems/evermatter/issues/3549)) ([09dd46f](https://github.com/substrate-systems/evermatter/commit/09dd46f6e71f48d9d55048b9328efcc6af98cb65))
* Keep long upkeep out of the vault boundary ([#3489](https://github.com/substrate-systems/evermatter/issues/3489)) ([5cb293b](https://github.com/substrate-systems/evermatter/commit/5cb293b6785e9c42f03568da8bc73bff7cb4c7ed))
* **maintenance:** keep reads, saves and cancel answering while a store-mode job runs ([#3545](https://github.com/substrate-systems/evermatter/issues/3545)) ([ecdb2d8](https://github.com/substrate-systems/evermatter/commit/ecdb2d882b10e851904bb631ae6a4b4d14afe07c))
* **maintenance:** make Markdown saved as .md.bin searchable ([#3554](https://github.com/substrate-systems/evermatter/issues/3554)) ([b075174](https://github.com/substrate-systems/evermatter/commit/b075174b672ba2671cce67be313a8aa7099f2f58))
* **media:** hand child results to the parent and back off failing offloads ([#3503](https://github.com/substrate-systems/evermatter/issues/3503)) ([ddf8e82](https://github.com/substrate-systems/evermatter/commit/ddf8e82c70104a254be1801077ebd767fa2888eb))
* **media:** name the offload scan's per-original hold apart from its allowance read ([#3540](https://github.com/substrate-systems/evermatter/issues/3540)) ([13cef51](https://github.com/substrate-systems/evermatter/commit/13cef51c69fb2f2b7101a39977958646f9df1679))
* **recall:** catch up a store-mode vault's vectors under the workstation policy ([#3537](https://github.com/substrate-systems/evermatter/issues/3537)) ([8f1d34e](https://github.com/substrate-systems/evermatter/commit/8f1d34e56b255bbaebd664beea717e04ddf208f4))
* **records:** place file-mode Records pages by their bytes ([#3533](https://github.com/substrate-systems/evermatter/issues/3533)) ([db76dc3](https://github.com/substrate-systems/evermatter/commit/db76dc33103aae2e24693183453cf37b2c024ed6))
* **skills:** settle switched-off skills and judge step reports apart ([#3506](https://github.com/substrate-systems/evermatter/issues/3506)) ([5530dff](https://github.com/substrate-systems/evermatter/commit/5530dff5ca0af3942fef6cadbc43d830cbf2d0ce))


## [0.216.0](https://github.com/substrate-systems/evermatter/compare/v0.215.0...v0.216.0) (2026-12-01)


### What's new

- **Updates can install while you are away**

  An update of Evermatter on your own computer can now finish without you at the keyboard\. If it cannot finish safely\, it stops and leaves a report saying what to do next\.

- **Find photos by album and date**

  Asking for photos from an album\, a folder or a month now finds them even when they hold no text\, each result names its album and date\, and a found note shows the photos in it\.

- **Saves take less time in big vaults**

  Saving to a vault with many record collections now takes less time\, and a save no longer waits for optional suggestions or stops after a slow start\.

- **Old assistant helpers get flagged**

  After you next refresh the helpers in your coding assistant by hand\, Evermatter tells you when they fall behind your memory service\.

- **Running totals show in busy memories**

  Asking what someone owes you now shows their running total even when your memory has a lot of other context to offer for the same question\.

- **Pages show who cites them again**

  A page again shows the records and plan items that cite it\.

- **Attached files save faster**

  Saving several attached files at once is now quick even in a large memory\, so other saves no longer wait behind it or come back busy\.

- **Moves and renames finish reliably**

  A move or rename now finishes instead of stopping partway\, a page that quotes a link to the moved page inside code no longer stops it\, and a large batch keeps its progress and goes on\.

- **Saves that wait their turn finish cleanly**

  A save that waited its turn now finishes when an unrelated change landed first\, says when a link names no page yet\, and a batch that saves only part names what it left out and keeps it to send again\.

- **Notes can point to their record collection**

  Your assistant can now link a note to the collection of records or plan items that holds its entries\, and that link counts as a real connection for the note\.

- **Assistants fix a refused call at once**

  Your assistant can change a record it just saved without looking it up first\, and a refused request names everything to fix at once instead of one problem per try\.

- **Files sent by link are kept**

  A file you or your assistant send through an upload link is now kept on arrival\, instead of being held with a save that failed\.

- **Small saves work when disk space runs low**

  Saving a short note or a small file no longer stops with a busy message while your disk still has room\. Large uploads still wait when space is short\.


### Features

* **hooks:** tell a session when its hooks are older than the service ([#3510](https://github.com/substrate-systems/evermatter/issues/3510)) ([ff17c68](https://github.com/substrate-systems/evermatter/commit/ff17c68287d868dbadd1c918905d72a6129569b1))
* name every problem in one refusal and return the record's id ([#3495](https://github.com/substrate-systems/evermatter/issues/3495)) ([dbecd9e](https://github.com/substrate-systems/evermatter/commit/dbecd9e4e62c4a7a8721b85b813cac6c76ceadcb))
* **relations:** let a page name the collection that holds its entries ([#3488](https://github.com/substrate-systems/evermatter/issues/3488)) ([f3ad8ed](https://github.com/substrate-systems/evermatter/commit/f3ad8ed5a4655c056cacbabaee8dee59dffd4348))
* **search:** find and show photos by album, folder and date ([#3466](https://github.com/substrate-systems/evermatter/issues/3466)) ([a0d7547](https://github.com/substrate-systems/evermatter/commit/a0d754761976ad45bda6828a179950bfcb256166))
* **store:** store each page's scope set and keep it current ([#3524](https://github.com/substrate-systems/evermatter/issues/3524)) ([a9f8899](https://github.com/substrate-systems/evermatter/commit/a9f88997e7f629c333895e8202b613a2cb81951b))
* **upgrade:** install a managed release unattended ([#3518](https://github.com/substrate-systems/evermatter/issues/3518)) ([c14fdfa](https://github.com/substrate-systems/evermatter/commit/c14fdfa16cb31ce779976237a110a87ac96dd00f))


### Bug Fixes

* **capture:** keep saving many attached files fast as the vault grows ([#3497](https://github.com/substrate-systems/evermatter/issues/3497)) ([940336c](https://github.com/substrate-systems/evermatter/commit/940336c8968c0dead8282e3a9a6ea8d5c9c65297))
* **curation:** finish moves and renames that stopped partway ([#3511](https://github.com/substrate-systems/evermatter/issues/3511)) ([7cffdef](https://github.com/substrate-systems/evermatter/commit/7cffdefb71851172793ad9b80b8cb9b9bacf8361))
* **governance:** withhold pages behind repeated byte-order marks ([#3536](https://github.com/substrate-systems/evermatter/issues/3536)) ([b4a302c](https://github.com/substrate-systems/evermatter/commit/b4a302cf9c89a4d91b88e7dadffb308b7f5848f5))
* Keep partly applied saves and retry saves that lost a race ([#3486](https://github.com/substrate-systems/evermatter/issues/3486)) ([ecdaa83](https://github.com/substrate-systems/evermatter/commit/ecdaa8381c8583a5ed0419d0e073dad8394d9274))
* **mcp:** ask memory tools for the request, not the user's words ([#3530](https://github.com/substrate-systems/evermatter/issues/3530)) ([dc39111](https://github.com/substrate-systems/evermatter/commit/dc3911168b39060108f16db39347e9c364d61097))
* **media:** keep small saves above the media upload floor ([#3499](https://github.com/substrate-systems/evermatter/issues/3499)) ([47424f5](https://github.com/substrate-systems/evermatter/commit/47424f5b1234a19cefcc3e48b718992d06bd1dda))
* **media:** stop the allowance rebuild from holding the store's write log open ([#3490](https://github.com/substrate-systems/evermatter/issues/3490)) ([fd677c6](https://github.com/substrate-systems/evermatter/commit/fd677c6ee9a3a559459ca1dbf699c03227b54047))
* **recall:** show a named person's running total when recall is busy ([#3521](https://github.com/substrate-systems/evermatter/issues/3521)) ([bd65170](https://github.com/substrate-systems/evermatter/commit/bd651702ce5f2e22b73e6b69c6c7b5985233f8d2))
* **service:** read every service environment file a unit declares ([#3502](https://github.com/substrate-systems/evermatter/issues/3502)) ([bd8d403](https://github.com/substrate-systems/evermatter/commit/bd8d403c6f8df6fefd31b073de972dc8b9bed195))
* **store:** lend the link snapshot from the store-mode proof ([#3508](https://github.com/substrate-systems/evermatter/issues/3508)) ([7458a59](https://github.com/substrate-systems/evermatter/commit/7458a595dfee9f8f77b24659b09be5860a9d0347))
* **store:** queue scope-set children only when their parent changes them ([#3535](https://github.com/substrate-systems/evermatter/issues/3535)) ([9396350](https://github.com/substrate-systems/evermatter/commit/9396350e98598be625739e528116a4f32c2e0545))
* **upload:** save files sent over HTTP in a store-mode vault ([#3501](https://github.com/substrate-systems/evermatter/issues/3501)) ([e5019ec](https://github.com/substrate-systems/evermatter/commit/e5019ec4ad6bd06e0746153a26a60cc275626406))


### Performance

* **find:** keep a store hub find and the warm-up within their budgets ([#3519](https://github.com/substrate-systems/evermatter/issues/3519)) ([7040a6d](https://github.com/substrate-systems/evermatter/commit/7040a6d9973cd28f392e734068271b947a479322))
* **records:** decide a guest's linked pages together and limit timeline indexes ([#3522](https://github.com/substrate-systems/evermatter/issues/3522)) ([930ad1a](https://github.com/substrate-systems/evermatter/commit/930ad1a455d96111c4b1daa3a1981b7c8573218e))
* **store:** spend less store-thread time on each save ([#3514](https://github.com/substrate-systems/evermatter/issues/3514)) ([a7878a6](https://github.com/substrate-systems/evermatter/commit/a7878a68dc4bf358788c9e2ab5b465bf7f6c24ff))


## [0.215.0](https://github.com/substrate-systems/evermatter/compare/v0.214.0...v0.215.0) (2026-11-30)


### What's new

- **Your skills are followed and checked**

  When your assistant uses one of your skills\, it now runs each step\, tells you what it skipped\, and offers to fix the skill\. A skill can also link another\.

- **Records and plans link to the records they name**

  Record and plan results now link to the records each reader may read\, and people you share a plan with no longer see links to pages hidden from them in its outline\.

- **Record values over time stay in order**

  A record\'s values over time never show a value ending before it began\.

- **One place for memory settings**

  Your assistant can now see and change how Evermatter works for you in one place\, and tell you what it is doing for you right now\.

- **Records remember when things changed**

  Tell your assistant when a change really happened\, such as a lamp moved last week\, fix a recorded change\, and ask where something was on a past date\.

- **Links to pages not written yet stay visible**

  A record that links to a page not written yet now shows the text you saved\, and the link starts working once exactly one page matches it\.

- **Say how people and things are related**

  Your assistant now records how people\, organizations and things relate\, such as spouse\, friend\, employer\, owner or a part that fits another\, instead of only noting that they are connected\.

- **Saves keep going while media moves**

  Saving a note no longer waits while your media moves to storage\, though during a large batch of changes an upload may ask you to try again shortly before your file is sent\.

- **Check a save’s outcome**

  Your assistant can use a save’s receipt to check whether it is still waiting\, completed\, or failed\.

- **Unconfirmed saves stay in view**

  Until a save is confirmed or you clear it\, your assistant hears about it whenever it recalls your memory\, and a save stuck for half an hour now fails so the saves behind it can go ahead\.

- **Assistants keep attached files**

  Your assistant can now keep a file you attach in the chat without asking you to run a command\, and it can tell you whether a file you sent through a link has arrived\.

- **Record lookups answer after a quiet spell**

  Asking your assistant to look up records right after Evermatter starts or sits idle now answers\, instead of sometimes saying it is busy and asking you to try again\.


### Features

* one plain settings tool, and speak-plainly follow-ups ([#3477](https://github.com/substrate-systems/evermatter/issues/3477)) ([daf68bf](https://github.com/substrate-systems/evermatter/commit/daf68bfad606ff6334eba072fcbb71dc1eeee143))
* **records:** add dark machinery for case-insensitive title lookup ([#3480](https://github.com/substrate-systems/evermatter/issues/3480)) ([ad41bff](https://github.com/substrate-systems/evermatter/commit/ad41bfff0f2524c5ae280ab7faef19e9bed15767))
* **records:** keep when each value took effect and query a field over time ([#3457](https://github.com/substrate-systems/evermatter/issues/3457)) ([b159e6a](https://github.com/substrate-systems/evermatter/commit/b159e6a1aa3eb8cadc4057c3105929c84344ba6f))
* **relations:** refuse plain links between any two entities and name how they relate ([#3468](https://github.com/substrate-systems/evermatter/issues/3468)) ([62a9e66](https://github.com/substrate-systems/evermatter/commit/62a9e660cda0bd7dda57525818ec2f5c79cd54f6))
* **release:** write each release's user notes into its changelog entry ([#3478](https://github.com/substrate-systems/evermatter/issues/3478)) ([b6f59bf](https://github.com/substrate-systems/evermatter/commit/b6f59bfc2cf4afa67b489583c83547805c8239b0))
* Show unconfirmed saves on recall and unstick the save queue ([#3467](https://github.com/substrate-systems/evermatter/issues/3467)) ([47a749e](https://github.com/substrate-systems/evermatter/commit/47a749ef12c042f53c425458ba758fe5101e6fee))
* **skills:** follow, compose and switch off vault skills ([#3498](https://github.com/substrate-systems/evermatter/issues/3498)) ([8c16bae](https://github.com/substrate-systems/evermatter/commit/8c16baef5e1221c440c75d4f6dc79b5682fa54a7))
* **uploads:** let agents keep attached files without a network send ([#3462](https://github.com/substrate-systems/evermatter/issues/3462)) ([a3cdbba](https://github.com/substrate-systems/evermatter/commit/a3cdbba3c9140b97c32a855102b9688e07234c2d))


### Bug Fixes

* **records:** keep hidden links out of plan outlines and resolve readable record links ([#3491](https://github.com/substrate-systems/evermatter/issues/3491)) ([a6d88d6](https://github.com/substrate-systems/evermatter/commit/a6d88d6c2f93fc81f9c119ed983b9f295b5235b2))
* **records:** let a Records read wait out a brief store lock as it opens ([#3470](https://github.com/substrate-systems/evermatter/issues/3470)) ([83dae79](https://github.com/substrate-systems/evermatter/commit/83dae799ca7efd332be28a5772309b4c1d176509))
* **records:** read the title-lookup query limits on each call ([#3500](https://github.com/substrate-systems/evermatter/issues/3500)) ([cb37f52](https://github.com/substrate-systems/evermatter/commit/cb37f5266b454b56324a3ad3e09de25524d4cd1b))
* **records:** show saved link values that name no page yet ([#3484](https://github.com/substrate-systems/evermatter/issues/3484)) ([698bad9](https://github.com/substrate-systems/evermatter/commit/698bad9b3b934369856d6f4765a1b7b663cadec1))


### Performance

* **media:** read the store-mode media allowance from the binding projection ([#3465](https://github.com/substrate-systems/evermatter/issues/3465)) ([b15550a](https://github.com/substrate-systems/evermatter/commit/b15550afc31f8551e9b79a1377ae657d0ddf302d))
* **store:** cheaper store-mode re-checks, staging and ranking, with a dispatch-only load drill ([#3475](https://github.com/substrate-systems/evermatter/issues/3475)) ([240b2c3](https://github.com/substrate-systems/evermatter/commit/240b2c385b5f0dc4d1675d5dad9b82cfe74177e7))


## [0.214.0](https://github.com/substrate-systems/evermatter/compare/v0.213.0...v0.214.0) (2026-11-30)


### Features

* **records:** find works by exact title ([#3449](https://github.com/substrate-systems/evermatter/issues/3449)) ([ebe33d2](https://github.com/substrate-systems/evermatter/commit/ebe33d2ee5f1bb8f756072b81f50dee987f6dfc5))
* **records:** tell agents when the same failure keeps coming back ([#3450](https://github.com/substrate-systems/evermatter/issues/3450)) ([aa07717](https://github.com/substrate-systems/evermatter/commit/aa077171f58ca2b297634b68b02794a94fba5f23))
* speak plainly to agents in tool text, recall replies and refusals ([#3460](https://github.com/substrate-systems/evermatter/issues/3460)) ([d08596e](https://github.com/substrate-systems/evermatter/commit/d08596e3fe0ca8ac488db63a364afdc69fcc627a))


### Bug Fixes

* **infra:** accept sign-in only from the two production hosts ([#3463](https://github.com/substrate-systems/evermatter/issues/3463)) ([3008fda](https://github.com/substrate-systems/evermatter/commit/3008fdafa3b49376c7e737cdf0c3b45836ae68fb))
* **intake:** scope queued save receipts to their login ([#3421](https://github.com/substrate-systems/evermatter/issues/3421)) ([187e27c](https://github.com/substrate-systems/evermatter/commit/187e27cef9cb8e26501168612eda78edf875da25))
* **media:** let agents show and download the photos they find ([#3459](https://github.com/substrate-systems/evermatter/issues/3459)) ([3262776](https://github.com/substrate-systems/evermatter/commit/32627760b4606c545ec2c36615d4c9dc5b9d7ee5))
* **media:** preserve recovery receipts for moved media notes ([#3452](https://github.com/substrate-systems/evermatter/issues/3452)) ([871fb61](https://github.com/substrate-systems/evermatter/commit/871fb616ea5caef3f1b49a87de48bb1539e38e7e))
* **records:** read committed rows during store contention ([#3422](https://github.com/substrate-systems/evermatter/issues/3422)) ([88b4c04](https://github.com/substrate-systems/evermatter/commit/88b4c046cc96ca291c748617e18024cecfe22c6f))
* **store:** store-mode moves, deletes and restores answer from the store ([#3461](https://github.com/substrate-systems/evermatter/issues/3461)) ([eb25fea](https://github.com/substrate-systems/evermatter/commit/eb25fea2154d4a2115a8a41145d94dedbad40ec0))


### Performance

* **store:** keep the store's write log bounded behind a slow reader ([#3464](https://github.com/substrate-systems/evermatter/issues/3464)) ([0ae282f](https://github.com/substrate-systems/evermatter/commit/0ae282f4e0109028857d6e83cbdf121831f8879b))

## [0.213.0](https://github.com/substrate-systems/evermatter/compare/v0.212.0...v0.213.0) (2026-11-29)


### Features

* **cloud:** read the cluster from the operator's machine with a revocable token ([#3336](https://github.com/substrate-systems/evermatter/issues/3336)) ([0e29206](https://github.com/substrate-systems/evermatter/commit/0e29206cd68bac1460b9fb10eb6305d90a4dcb9d))


### Bug Fixes

* **cloud:** refuse an empty NetBird interface and never store an empty reader line ([#3447](https://github.com/substrate-systems/evermatter/issues/3447)) ([dd0781a](https://github.com/substrate-systems/evermatter/commit/dd0781a662baa8d4c5eaec0a0b6be8238d3e6aed))
* **recall:** keep links to recalled passages usable after edits ([#3451](https://github.com/substrate-systems/evermatter/issues/3451)) ([4d7b2da](https://github.com/substrate-systems/evermatter/commit/4d7b2dad531f47d016ecba64e6e9b486809c3ec8))
* **service:** keep store upgrades from waiting on an old graph ([#3446](https://github.com/substrate-systems/evermatter/issues/3446)) ([e907a73](https://github.com/substrate-systems/evermatter/commit/e907a73efb074b81e264c80a150d1ef11ea5d144))

## [0.212.0](https://github.com/substrate-systems/evermatter/compare/v0.211.3...v0.212.0) (2026-11-29)


### Features

* Keep links to observations through edits and moves ([#3435](https://github.com/substrate-systems/evermatter/issues/3435)) ([a30ed52](https://github.com/substrate-systems/evermatter/commit/a30ed52d96ec962d40fbed14ee62abe52a93ef61))


### Bug Fixes

* **media:** let saves proceed during offload scans ([#3439](https://github.com/substrate-systems/evermatter/issues/3439)) ([7c8b089](https://github.com/substrate-systems/evermatter/commit/7c8b089ae2566982672cd4e7a9d26011e600535e))
* **recall:** fit directly touched profiles before ancestors ([#3427](https://github.com/substrate-systems/evermatter/issues/3427)) ([df9be40](https://github.com/substrate-systems/evermatter/commit/df9be4027bf1674c006453e8337277d5f0986343))

## [0.211.3](https://github.com/substrate-systems/evermatter/compare/v0.211.2...v0.211.3) (2026-11-29)


### Bug Fixes

* **context:** distinguish chosen workflows from search leads ([#3345](https://github.com/substrate-systems/evermatter/issues/3345)) ([572c0cb](https://github.com/substrate-systems/evermatter/commit/572c0cbf171ca7a68686fe671d7768142361c992))

## [0.211.2](https://github.com/substrate-systems/evermatter/compare/v0.211.1...v0.211.2) (2026-11-28)


### Bug Fixes

* keep replaced claims out of personal recall ([#3416](https://github.com/substrate-systems/evermatter/issues/3416)) ([523dfcb](https://github.com/substrate-systems/evermatter/commit/523dfcbf22c4e6361fd158743e3286a521a8e4b6))

## [0.211.1](https://github.com/substrate-systems/evermatter/compare/v0.211.0...v0.211.1) (2026-11-28)


### Bug Fixes

* **intake:** keep failed saves under their original receipt ([#3415](https://github.com/substrate-systems/evermatter/issues/3415)) ([0427c2f](https://github.com/substrate-systems/evermatter/commit/0427c2fa8f375cf9a31b381ad94cf820375377c9))
* **recall:** keep named notes ahead of incidental matches ([#3417](https://github.com/substrate-systems/evermatter/issues/3417)) ([a286e02](https://github.com/substrate-systems/evermatter/commit/a286e023dc50f42b03122aa687fd6a7456974cc0))

## [0.211.0](https://github.com/substrate-systems/evermatter/compare/v0.210.2...v0.211.0) (2026-11-28)


### Features

* **import:** keep captions from Google Photos Takeout ([#3402](https://github.com/substrate-systems/evermatter/issues/3402)) ([75f5b59](https://github.com/substrate-systems/evermatter/commit/75f5b59d66ef3b8f579a0b5521c1e0dec63deb23))
* **store:** keep observation relationships with the vault ([#3394](https://github.com/substrate-systems/evermatter/issues/3394)) ([3ef4296](https://github.com/substrate-systems/evermatter/commit/3ef42967a2f17eec45d80b7a1403e44221cae3bc))


### Bug Fixes

* **mcp:** refuse undeclared values before queueing ([#3405](https://github.com/substrate-systems/evermatter/issues/3405)) ([2d414d0](https://github.com/substrate-systems/evermatter/commit/2d414d021e9808090ea06bab516b80ffb863ad0c))
* **records:** return queued save receipts at the intake deadline ([#3413](https://github.com/substrate-systems/evermatter/issues/3413)) ([9f90b4d](https://github.com/substrate-systems/evermatter/commit/9f90b4d9c60ce1dccd8df0242033f281f91e6041))
* **service:** let slow workers finish stopping during upgrades ([#3410](https://github.com/substrate-systems/evermatter/issues/3410)) ([a04b37b](https://github.com/substrate-systems/evermatter/commit/a04b37bb2b6dcdcf9726b3878347329e9fe3efb2))
* **store:** preserve queued observation saves ([#3412](https://github.com/substrate-systems/evermatter/issues/3412)) ([95a1e04](https://github.com/substrate-systems/evermatter/commit/95a1e04828e7a4fe7aba398528e9cda1587cf2ae))

## [0.210.2](https://github.com/substrate-systems/evermatter/compare/v0.210.1...v0.210.2) (2026-11-28)


### Bug Fixes

* **skill:** tell assistants when to read before retrying ([#3399](https://github.com/substrate-systems/evermatter/issues/3399)) ([6df06ab](https://github.com/substrate-systems/evermatter/commit/6df06abca46590c96104e5d94b19216d270a16a0))
* **writes:** preserve refusal order, receipts, and queued saves ([#3392](https://github.com/substrate-systems/evermatter/issues/3392)) ([4cf4f7b](https://github.com/substrate-systems/evermatter/commit/4cf4f7b73bb7b1d71cfda4ade5e287e555d5eb2f))


### Performance

* **preview:** finish governed Source reclassification previews at scale ([#3218](https://github.com/substrate-systems/evermatter/issues/3218)) ([b0e2816](https://github.com/substrate-systems/evermatter/commit/b0e2816685fae55369db7f8758a8d6435d1e21a7))

## [0.210.1](https://github.com/substrate-systems/evermatter/compare/v0.210.0...v0.210.1) (2026-11-28)


### Bug Fixes

* **retrieval:** admit store-mode search after restart ([#3396](https://github.com/substrate-systems/evermatter/issues/3396)) ([c4b07a2](https://github.com/substrate-systems/evermatter/commit/c4b07a26e85f5eff29436624d8efe342d22b6422))
* **writes:** refuse a plan value the vault never defines before queueing it ([#3373](https://github.com/substrate-systems/evermatter/issues/3373)) ([7ceef9b](https://github.com/substrate-systems/evermatter/commit/7ceef9b732cb765013a810fcdb904e78b51eb16c))

## [0.210.0](https://github.com/substrate-systems/evermatter/compare/v0.209.0...v0.210.0) (2026-11-28)


### Features

* **store:** derive links to individual claims ([#3386](https://github.com/substrate-systems/evermatter/issues/3386)) ([03a9025](https://github.com/substrate-systems/evermatter/commit/03a9025edbedd848f6365b9a2ecda34ae4976a8e))


### Bug Fixes

* **cli:** show the current service check command ([#3390](https://github.com/substrate-systems/evermatter/issues/3390)) ([0372a11](https://github.com/substrate-systems/evermatter/commit/0372a11bc0f33292305fc7a947761531b790adf7))
* **imports:** keep less memory while filing large folders ([#3383](https://github.com/substrate-systems/evermatter/issues/3383)) ([5f16a9e](https://github.com/substrate-systems/evermatter/commit/5f16a9ecb85e1c2feb5b99e1d28ca6196cf46113))
* **media:** set aside a file that keeps crashing media processing ([#3382](https://github.com/substrate-systems/evermatter/issues/3382)) ([5e15dcf](https://github.com/substrate-systems/evermatter/commit/5e15dcf8b60f5a8f4dddea11f1872862a717f45d))
* **observations:** keep dated entries with their section ([#3388](https://github.com/substrate-systems/evermatter/issues/3388)) ([23b8a48](https://github.com/substrate-systems/evermatter/commit/23b8a484c8abbaa4ad4fef69cb486a9c9cfd26d9))
* **recall:** keep recorded positions when another save lands mid-request ([#3372](https://github.com/substrate-systems/evermatter/issues/3372)) ([17d7d1f](https://github.com/substrate-systems/evermatter/commit/17d7d1f0bb5b9fba56546e1760b6f4e23baf6b4e))
* **records:** send each query row once by default ([#3389](https://github.com/substrate-systems/evermatter/issues/3389)) ([f43ba7d](https://github.com/substrate-systems/evermatter/commit/f43ba7d58745ee4237498fab963e81c80c76bce1))
* **rehearsal:** report page rates when an import hits its deadline ([#3385](https://github.com/substrate-systems/evermatter/issues/3385)) ([08d4569](https://github.com/substrate-systems/evermatter/commit/08d45691ed27ac8b5c057faa0edfa4b8b0607a20))
* **release:** publish only its own tag's notes in a run on a release tag ([#3376](https://github.com/substrate-systems/evermatter/issues/3376)) ([e240715](https://github.com/substrate-systems/evermatter/commit/e2407154217ff045663fde7fa9e66627e5b42db0))
* **upload:** advise covering authenticators and archive the sensitivity capture change ([#3380](https://github.com/substrate-systems/evermatter/issues/3380)) ([2b9c4b2](https://github.com/substrate-systems/evermatter/commit/2b9c4b2c40a7a708b931de065b5c5f5e8b9c34ac))


### Performance

* **egress:** decide a packet's store pages on one request, not one per page ([#3381](https://github.com/substrate-systems/evermatter/issues/3381)) ([28c3c4b](https://github.com/substrate-systems/evermatter/commit/28c3c4bea8cca31b7ed99b9518059c46d52026d6))

## [0.209.0](https://github.com/substrate-systems/evermatter/compare/v0.208.0...v0.209.0) (2026-11-28)


### Features

* **capture:** keep sensitive material in full and record its sensitivity classes ([#3331](https://github.com/substrate-systems/evermatter/issues/3331)) ([bcd7596](https://github.com/substrate-systems/evermatter/commit/bcd759664708d3d405317bc0f2b67f3e200e5a56))
* **capture:** save what the person says in passing, whatever the task ([#3342](https://github.com/substrate-systems/evermatter/issues/3342)) ([373f086](https://github.com/substrate-systems/evermatter/commit/373f086c854c7b0d85d391762e08f2bba6b9e30c))
* **cli:** name the evermatter command in every message, help text and doc ([#3353](https://github.com/substrate-systems/evermatter/issues/3353)) ([5f8f150](https://github.com/substrate-systems/evermatter/commit/5f8f150f198e309e60df31829e10d1242cf32e90))
* **doctor:** show which MCP clients declare which protocol features ([#3333](https://github.com/substrate-systems/evermatter/issues/3333)) ([577edad](https://github.com/substrate-systems/evermatter/commit/577edad7723040190a4f7e29862562afb07e8bab))
* **faces:** find photos and videos by the people in them ([#3307](https://github.com/substrate-systems/evermatter/issues/3307)) ([caafeb4](https://github.com/substrate-systems/evermatter/commit/caafeb4f8d95fe630196d20ed1a2cff3a4b2181e))
* **helm:** give the Cloud gateway the product site origin ([#3354](https://github.com/substrate-systems/evermatter/issues/3354)) ([d50f3fe](https://github.com/substrate-systems/evermatter/commit/d50f3fecdd7e1d5a7ce8b9305e0388e5d553c5e5))
* **import:** file each Evernote note and each Gmail message as its own Source ([#3325](https://github.com/substrate-systems/evermatter/issues/3325)) ([65860a7](https://github.com/substrate-systems/evermatter/commit/65860a707199a615c2bc00b429ec9ea8140fa492))
* **infra:** manage the sign-in Turnstile widget in the foundation root ([#3365](https://github.com/substrate-systems/evermatter/issues/3365)) ([a8025ed](https://github.com/substrate-systems/evermatter/commit/a8025ed9bb94aa702cddef8288a9cf626650aa66))
* **recall:** show a named person's running tally from Records ([#3349](https://github.com/substrate-systems/evermatter/issues/3349)) ([3a038b8](https://github.com/substrate-systems/evermatter/commit/3a038b863f11e50f803696e45c314ce444d446a0))
* **records:** import a Markdown table into a Records collection in one call ([#3348](https://github.com/substrate-systems/evermatter/issues/3348)) ([96de61a](https://github.com/substrate-systems/evermatter/commit/96de61a4c1a26acf98ca9c8954d5be6442d8a205))
* **release:** publish each release's user notes and start its page with What's new ([#3361](https://github.com/substrate-systems/evermatter/issues/3361)) ([6fdec03](https://github.com/substrate-systems/evermatter/commit/6fdec033abc385e30f7e15d6e394e88785cb5c3f))
* **settings:** every writer emits EVERMATTER_* and no file keeps two names ([#3335](https://github.com/substrate-systems/evermatter/issues/3335)) ([eefbaf5](https://github.com/substrate-systems/evermatter/commit/eefbaf53dbd51f2a46d7cd0ef4a3bbbbbe2f63a4))
* **skills:** rebuild the shipped skills on the published tool surface ([#3237](https://github.com/substrate-systems/evermatter/issues/3237)) ([2dcfc01](https://github.com/substrate-systems/evermatter/commit/2dcfc01fb5eb2c672889e9f755509f7703e29b7c))
* **speech:** name each microphone's lines when a recording declares its tracks ([#3351](https://github.com/substrate-systems/evermatter/issues/3351)) ([e65039d](https://github.com/substrate-systems/evermatter/commit/e65039d11f05b44f398e27db22708587921f1952))
* **whats-new:** give every user note its short title ([#3314](https://github.com/substrate-systems/evermatter/issues/3314)) ([0274961](https://github.com/substrate-systems/evermatter/commit/02749617c5a909b9db952d0bc1a3df1a177569d6))
* **writes:** land a new folder in its separator look-alike and merge such pairs ([#3363](https://github.com/substrate-systems/evermatter/issues/3363)) ([059b0dd](https://github.com/substrate-systems/evermatter/commit/059b0dd814dd759b5b6e23551b8352edde53895e))


### Bug Fixes

* **benchmarks:** let the actors run the evermatter command ([#3374](https://github.com/substrate-systems/evermatter/issues/3374)) ([81dd390](https://github.com/substrate-systems/evermatter/commit/81dd390d2714b02a366064be997c7f8bbd777e6c))
* **capture:** skip pages saved while the capture census reads them ([#3332](https://github.com/substrate-systems/evermatter/issues/3332)) ([a75de37](https://github.com/substrate-systems/evermatter/commit/a75de37044d5f296eb07d9a3dfdd593c583fd90f))
* **capture:** take saves that land while the census lists a folder ([#3347](https://github.com/substrate-systems/evermatter/issues/3347)) ([245140c](https://github.com/substrate-systems/evermatter/commit/245140c41c9077680f71b8d3cb774bb42307d2d1))
* **cloud-deploy:** stop on a registry token answer that is not an object ([#3306](https://github.com/substrate-systems/evermatter/issues/3306)) ([1518d88](https://github.com/substrate-systems/evermatter/commit/1518d889b8c02a046485086c0e42ed808ce06062))
* **cloud-rehearsal:** end a hung cell call at the deadline and keep the report ([#3362](https://github.com/substrate-systems/evermatter/issues/3362)) ([385b2fe](https://github.com/substrate-systems/evermatter/commit/385b2fedac09e78201b35891390d812e7929717b))
* **cloud-restore:** judge the restore drill on what the backup read ([#3323](https://github.com/substrate-systems/evermatter/issues/3323)) ([2d3c6cc](https://github.com/substrate-systems/evermatter/commit/2d3c6cc97891452fcb930f582d770153d9921350))
* **export:** refuse a case-split vault before the pause copies anything ([#3352](https://github.com/substrate-systems/evermatter/issues/3352)) ([4d4c239](https://github.com/substrate-systems/evermatter/commit/4d4c23944e4bb6f946ae485be029df87be484580))
* **export:** verify a Cloud export with one download of its archive ([#3359](https://github.com/substrate-systems/evermatter/issues/3359)) ([751b48c](https://github.com/substrate-systems/evermatter/commit/751b48c66557aa8a8b0299c52620628109123272))
* **faces:** tell the owner how to turn faces off on a newer face store ([#3329](https://github.com/substrate-systems/evermatter/issues/3329)) ([8c6b07a](https://github.com/substrate-systems/evermatter/commit/8c6b07a733b134b6404fe9980167ebd086c86ed0))
* **imports:** end every import step for a waiting write and keep a later page's plan cheap ([#3318](https://github.com/substrate-systems/evermatter/issues/3318)) ([26ba98b](https://github.com/substrate-systems/evermatter/commit/26ba98b9ab023a87d6c556de3b258abb6786a8b9))
* **recall:** look up later questions and jobs under way in skills-only clients ([#3355](https://github.com/substrate-systems/evermatter/issues/3355)) ([2ab048a](https://github.com/substrate-systems/evermatter/commit/2ab048a3888eb8dd184646ffa42f5ec8e76723a0))
* **recall:** name the warm-up an index_warming answer waits on ([#3358](https://github.com/substrate-systems/evermatter/issues/3358)) ([877c95b](https://github.com/substrate-systems/evermatter/commit/877c95ba01f60646a813342ffd58537bc6891717))
* **recall:** wait a bounded time for a fresh process's warm-up before abstaining ([#3344](https://github.com/substrate-systems/evermatter/issues/3344)) ([1099cf8](https://github.com/substrate-systems/evermatter/commit/1099cf89292e5f544f1190af731cb30390d670aa))
* **records:** name the row and collection in a store write's receipt ([#3339](https://github.com/substrate-systems/evermatter/issues/3339)) ([2acc3b1](https://github.com/substrate-systems/evermatter/commit/2acc3b1f80db54f3ef2eff06a43d32b4824a6d34))
* **search:** keep a full rebuild to one extra catalogue copy and wait when the disk is nearly full ([#3326](https://github.com/substrate-systems/evermatter/issues/3326)) ([cfe1e90](https://github.com/substrate-systems/evermatter/commit/cfe1e900bec94d99505a02b514214f3cf306f61b))
* **search:** keep search current during a large import without full rebuilds ([#3356](https://github.com/substrate-systems/evermatter/issues/3356)) ([1b6289d](https://github.com/substrate-systems/evermatter/commit/1b6289d03b88545d1fc1e42423ca7a6390823b92))
* **store:** refuse a write outside the vault without naming the host path ([#3341](https://github.com/substrate-systems/evermatter/issues/3341)) ([d48d163](https://github.com/substrate-systems/evermatter/commit/d48d163190f7acbeabd0d84f5a30ed4b78a2d80f))
* **whats-new:** give the instructions note its title ([#3330](https://github.com/substrate-systems/evermatter/issues/3330)) ([13c4c35](https://github.com/substrate-systems/evermatter/commit/13c4c35a1656fd343e6ac3c303e5ca8e1f75d857))
* **writes:** keep the dates of a dated observation and ignore a review field where no review applies ([#3338](https://github.com/substrate-systems/evermatter/issues/3338)) ([061b5b1](https://github.com/substrate-systems/evermatter/commit/061b5b1c7327e8ff2dda9326a973d2d6ebeb2935))
* **writes:** refuse a record value its collection never declares before queueing it ([#3350](https://github.com/substrate-systems/evermatter/issues/3350)) ([a8dc68d](https://github.com/substrate-systems/evermatter/commit/a8dc68da06a929022e1bac56f1fe3fcf3463a8b2))

## [0.208.0](https://github.com/substrate-systems/evermatter/compare/v0.207.0...v0.208.0) (2026-11-27)


### Features

* **cloud-deploy:** roll out the newest release the platform carries ([#3281](https://github.com/substrate-systems/evermatter/issues/3281)) ([77643b3](https://github.com/substrate-systems/evermatter/commit/77643b36701d5d3f1bc3adf6469fbaad01d487c6))
* **import:** file each conversation of a ChatGPT or Claude export as its own Source ([#3292](https://github.com/substrate-systems/evermatter/issues/3292)) ([9fa7141](https://github.com/substrate-systems/evermatter/commit/9fa71412886da8f09bb456bd7893d5267b8174a4))
* **imports:** keep finished transcripts when a folder is adopted ([#3297](https://github.com/substrate-systems/evermatter/issues/3297)) ([cbaf8b0](https://github.com/substrate-systems/evermatter/commit/cbaf8b0d1a1f91053c8cdc8026a8746c2b7cf70c))
* **retrieval:** apply dimensions before result limits ([#3293](https://github.com/substrate-systems/evermatter/issues/3293)) ([99f25df](https://github.com/substrate-systems/evermatter/commit/99f25dfac5135c004fd268bb1ecf65286dcdc7ab))
* **whats-new:** give each user note a short title that opens its sentence ([#3312](https://github.com/substrate-systems/evermatter/issues/3312)) ([f007006](https://github.com/substrate-systems/evermatter/commit/f00700659228bba1a9faefdab4e05399d480086c))
* **writes:** queue a busy save within two seconds ([#3308](https://github.com/substrate-systems/evermatter/issues/3308)) ([be8652b](https://github.com/substrate-systems/evermatter/commit/be8652b7c09c284f1704afa579ff4e0adffbc2eb))


### Bug Fixes

* **imports:** name why a Cloud import Job failed and cut the unpacker's memory per member ([#3294](https://github.com/substrate-systems/evermatter/issues/3294)) ([34cd236](https://github.com/substrate-systems/evermatter/commit/34cd236ee77c8c8496425ae24f2413c6f5e928ee))
* **observe:** leave a compact add with relations to the page before refusing its metadata ([#3286](https://github.com/substrate-systems/evermatter/issues/3286)) ([4ba8e9b](https://github.com/substrate-systems/evermatter/commit/4ba8e9b5085689ad1706fcc87695a6f051de7de5))
* **observe:** offer only the rich-kind exit when a refused dated save also carries relations ([#3295](https://github.com/substrate-systems/evermatter/issues/3295)) ([af70f7b](https://github.com/substrate-systems/evermatter/commit/af70f7b5aad4917753d2bfc3ef36e45c4c485f1c))
* **store:** bound the per-check read of underived pages ([#3282](https://github.com/substrate-systems/evermatter/issues/3282)) ([04a1e1b](https://github.com/substrate-systems/evermatter/commit/04a1e1bc2229d80f7d785fbd44607a33e807ce23))
* **store:** keep derivation failures cheap ([#3296](https://github.com/substrate-systems/evermatter/issues/3296)) ([24a9bd5](https://github.com/substrate-systems/evermatter/commit/24a9bd554eec728f57e2861af9a027e9f2f21b03))
* **store:** stage the graph tables from the files when a vault enters store mode ([#3310](https://github.com/substrate-systems/evermatter/issues/3310)) ([7a11dd2](https://github.com/substrate-systems/evermatter/commit/7a11dd206648512c896e2e5fd8320d15817456c9))
* **store:** stop the store's page decisions at the request deadline ([#3300](https://github.com/substrate-systems/evermatter/issues/3300)) ([97e4372](https://github.com/substrate-systems/evermatter/commit/97e437252ed988dbaf8c431c5775d76782e6d684))
* **writes:** refuse a busy save its own arguments condemn instead of queueing it ([#3305](https://github.com/substrate-systems/evermatter/issues/3305)) ([237e5c1](https://github.com/substrate-systems/evermatter/commit/237e5c1f59b9556f85b74695792d5ed635a4f8b0))


### Performance

* **imports:** file large imports with less fixed work per chunk ([#3273](https://github.com/substrate-systems/evermatter/issues/3273)) ([64e8f19](https://github.com/substrate-systems/evermatter/commit/64e8f1998f1aad9f2bc2d9c3a21fa21e1fd74633))
* **retrieval:** bound exact dimension checks and report the stop as partial coverage ([#3301](https://github.com/substrate-systems/evermatter/issues/3301)) ([e8e2be7](https://github.com/substrate-systems/evermatter/commit/e8e2be76764a017c8b7d5a67d9338b1dcfadd8c4))
* **writes:** time the post-commit steps that had no span ([#3290](https://github.com/substrate-systems/evermatter/issues/3290)) ([dc2d6b0](https://github.com/substrate-systems/evermatter/commit/dc2d6b0122b6626114eaf416c525c797a14be1e8))

## [0.207.0](https://github.com/substrate-systems/evermatter/compare/v0.206.1...v0.207.0) (2026-11-26)


### Features

* **media:** attach speech results from the owner's agent and name speakers after the fact ([#3257](https://github.com/substrate-systems/evermatter/issues/3257)) ([5123e56](https://github.com/substrate-systems/evermatter/commit/5123e567fbd909f9341771f85c20cdd52c7fd102))


### Bug Fixes

* **cloud-import:** ask the cell to file a folder that goes as one import ([#3277](https://github.com/substrate-systems/evermatter/issues/3277)) ([c958257](https://github.com/substrate-systems/evermatter/commit/c9582575eda5d91f8cd28e1b26453eb25f389c5d))
* **curation:** run a relocation to the end on the live surface and in store mode ([#3254](https://github.com/substrate-systems/evermatter/issues/3254)) ([091cd78](https://github.com/substrate-systems/evermatter/commit/091cd783d10c4786a9d7c7e2d11d09eac7f2500b))
* **records:** read a derived collection with query_records' ordinary arguments ([#3252](https://github.com/substrate-systems/evermatter/issues/3252)) ([de84d40](https://github.com/substrate-systems/evermatter/commit/de84d40cce45e24cddedf9dbedaa99deb57a0192))
* **release-notes:** register the notice lock file and test Home on the cell's transport ([#3279](https://github.com/substrate-systems/evermatter/issues/3279)) ([3b03e87](https://github.com/substrate-systems/evermatter/commit/3b03e87065927f77e8a590ee39d2e01e997c0a34))
* **review:** keep review reads with no held pass inside the request budget ([#3274](https://github.com/substrate-systems/evermatter/issues/3274)) ([b613d75](https://github.com/substrate-systems/evermatter/commit/b613d75e9a70d9b60d343926b51e0bbbf983052f))
* **store:** bound how long derivation holds the store thread ([#3272](https://github.com/substrate-systems/evermatter/issues/3272)) ([cae9936](https://github.com/substrate-systems/evermatter/commit/cae993691ae09d68441add1af6b80b700760b142))
* **writes:** keep a capture of caller file links out of the write intake ([#3283](https://github.com/substrate-systems/evermatter/issues/3283)) ([ab6d669](https://github.com/substrate-systems/evermatter/commit/ab6d6698249addc0f18e50563230f18e047b035b))
* **writes:** refuse a write's first commit once its call's time is spent ([#3278](https://github.com/substrate-systems/evermatter/issues/3278)) ([c5e04e3](https://github.com/substrate-systems/evermatter/commit/c5e04e3e571a69f478ac904c556309060b91ad7f))

## [0.206.1](https://github.com/substrate-systems/evermatter/compare/v0.206.0...v0.206.1) (2026-11-26)


### Bug Fixes

* **lexstore:** keep a Source erasure across a repair rebuild ([#3258](https://github.com/substrate-systems/evermatter/issues/3258)) ([472a295](https://github.com/substrate-systems/evermatter/commit/472a2953ae1f4b8db102eea6565f91602860d732))
* **store:** decide store-owned pages beside the store thread ([#3246](https://github.com/substrate-systems/evermatter/issues/3246)) ([54fc32b](https://github.com/substrate-systems/evermatter/commit/54fc32bead692da1f5ef9f5c0ede2d0594353f78))


### Performance

* **store:** give an existing store the catalogue change journal at its next derivation ([#3251](https://github.com/substrate-systems/evermatter/issues/3251)) ([62ee89b](https://github.com/substrate-systems/evermatter/commit/62ee89bbcede71d94cf9c6b427145c5892bec39d))

## [0.206.0](https://github.com/substrate-systems/evermatter/compare/v0.205.0...v0.206.0) (2026-11-25)


### Features

* **imports:** file staged imports on the cell and record their origin ([#3245](https://github.com/substrate-systems/evermatter/issues/3245)) ([3c63861](https://github.com/substrate-systems/evermatter/commit/3c638617773a7c5cc57e06a76e9aa67c8210b703))
* **settings:** accept EVERMATTER_ setting names in every reader (settings release S1) ([#3236](https://github.com/substrate-systems/evermatter/issues/3236)) ([866bc5b](https://github.com/substrate-systems/evermatter/commit/866bc5b5d021cbcf3bac1d8e3c42c8869f7f7506))


### Bug Fixes

* **activation:** stop the final guard at the call's deadline ([#3259](https://github.com/substrate-systems/evermatter/issues/3259)) ([4493575](https://github.com/substrate-systems/evermatter/commit/44935752618fb7d9416910f3b22b271988ade2e9))
* **egress:** withhold a page the store refuses as not found, not the whole response ([#3247](https://github.com/substrate-systems/evermatter/issues/3247)) ([4067257](https://github.com/substrate-systems/evermatter/commit/4067257ac895cd36dc7ff5be4a6765a2ceb4fb58))
* **imports:** bind and dispatch the filer's calls in one place ([#3263](https://github.com/substrate-systems/evermatter/issues/3263)) ([0d4dfd0](https://github.com/substrate-systems/evermatter/commit/0d4dfd0efd7312131ef61da8ac31aa92052328ba))
* **records:** stop Records queries walking the vault for links while a corpus is coming ([#3230](https://github.com/substrate-systems/evermatter/issues/3230)) ([d44fa57](https://github.com/substrate-systems/evermatter/commit/d44fa57f8e56401d2bd1c77d552079a19c869eac))
* **vault:** stop folder splits growing and merge them on request ([#3235](https://github.com/substrate-systems/evermatter/issues/3235)) ([38506c0](https://github.com/substrate-systems/evermatter/commit/38506c008b965f20d244d88cec59e02008191cf8))
* **writes:** refuse argument-decided writes before vault-sized work and resolve refs from the identity projection ([#3267](https://github.com/substrate-systems/evermatter/issues/3267)) ([2859c1e](https://github.com/substrate-systems/evermatter/commit/2859c1e49ba259cf6c2e06414e4d6f18751cb8ec))


### Performance

* **lexstore:** reread only the catalogue rows that a write changed ([#3229](https://github.com/substrate-systems/evermatter/issues/3229)) ([db7cb81](https://github.com/substrate-systems/evermatter/commit/db7cb81e75906bd8c189e31185b0ab2943f249ea))
* **recall:** patch the resident unit matrix from the changed parents instead of reloading it ([#3260](https://github.com/substrate-systems/evermatter/issues/3260)) ([6edb5f9](https://github.com/substrate-systems/evermatter/commit/6edb5f926060e9929f345e6c7f7f10340ec0cefb))
* **review-pass:** wait for requests in flight at the units of the audit and the scan ([#3266](https://github.com/substrate-systems/evermatter/issues/3266)) ([5bf7918](https://github.com/substrate-systems/evermatter/commit/5bf791897cd55cc5d44a6384d0c47c4e8c9dbda6))

## [0.205.0](https://github.com/substrate-systems/evermatter/compare/v0.204.0...v0.205.0) (2026-11-25)


### Features

* **cloud-deploy:** report a lagging fleet, pinned cells and failing runs daily ([#3224](https://github.com/substrate-systems/evermatter/issues/3224)) ([d4a9191](https://github.com/substrate-systems/evermatter/commit/d4a9191f1440093cbffad7a4e8e080451855d513))
* **cloud:** publish a cell's vault and media storage figures with its backup ([#3234](https://github.com/substrate-systems/evermatter/issues/3234)) ([a4027d9](https://github.com/substrate-systems/evermatter/commit/a4027d99d813ccfe6acc493ab4cbd2487b37f34d))
* **collections,planning,recall:** link rows and plan items to pages and show what cites a page ([#3168](https://github.com/substrate-systems/evermatter/issues/3168)) ([764ed99](https://github.com/substrate-systems/evermatter/commit/764ed99b75db0e9b1e858dd1a3b22016363f5453))
* **compat:** emit the evermatter agent names and add setup --migrate ([#3195](https://github.com/substrate-systems/evermatter/issues/3195)) ([abc5c46](https://github.com/substrate-systems/evermatter/commit/abc5c46fbc09dee248be37ce76c39008b3a11c02))
* **compat:** move the local plugin and URL registrations to evermatter, with one sign-in ([#3209](https://github.com/substrate-systems/evermatter/issues/3209)) ([44d427e](https://github.com/substrate-systems/evermatter/commit/44d427e733143bcbc7ba73283650fdf58eb417c1))
* **plugins:** add a hooks edition that uses an existing Evermatter connection ([#3205](https://github.com/substrate-systems/evermatter/issues/3205)) ([3fe6f74](https://github.com/substrate-systems/evermatter/commit/3fe6f7438fe45b116229b18bcd1ec4b3774ecfb4))
* **plugins:** serve a one-upload Claude plugin from each self-hosted server ([#3221](https://github.com/substrate-systems/evermatter/issues/3221)) ([744807c](https://github.com/substrate-systems/evermatter/commit/744807cc021c5d783b8b6508490384fd157d33b7))
* **records,upkeep:** show related pages on row creation and propose duplicate facts ([#3204](https://github.com/substrate-systems/evermatter/issues/3204)) ([a27e5f3](https://github.com/substrate-systems/evermatter/commit/a27e5f323b0bfdeb11ae2e3a567bf50a80585c1f))
* **records:** read a row's history by natural key, and propose per-field value timelines ([#3214](https://github.com/substrate-systems/evermatter/issues/3214)) ([dae15ce](https://github.com/substrate-systems/evermatter/commit/dae15ceacfb42f11421ee8c78fd3027effa5dfb8))
* tell users what changed after each update ([#3231](https://github.com/substrate-systems/evermatter/issues/3231)) ([eca722c](https://github.com/substrate-systems/evermatter/commit/eca722cc0d12b4ca7765e547d65e90c75456ab0a))
* **terraform:** resolve further Cloud MCP hostnames in their own zones ([#3206](https://github.com/substrate-systems/evermatter/issues/3206)) ([f8b1288](https://github.com/substrate-systems/evermatter/commit/f8b1288cef2c89886b7837611eb8e27c13dea425))


### Bug Fixes

* **capture:** let compact observations cite their Source, and say how to apply a saved file ([#3185](https://github.com/substrate-systems/evermatter/issues/3185)) ([de10c15](https://github.com/substrate-systems/evermatter/commit/de10c15a207d4039ec5d02c165e3cb1524c83eaf))
* **cellctl:** declare the cellctl image's FSL-1.1-ALv2 licence and ship its terms ([#3202](https://github.com/substrate-systems/evermatter/issues/3202)) ([75786eb](https://github.com/substrate-systems/evermatter/commit/75786eba195cf8bd89beaf9764f3db9805d70657))
* **cloud-deploy:** treat a non-JSON GitHub answer as a failed read ([#3242](https://github.com/substrate-systems/evermatter/issues/3242)) ([dcaef6d](https://github.com/substrate-systems/evermatter/commit/dcaef6db2a81b49a69842b19e58819b03d5fc380))
* **cloud:** restore custodian-provisioned cells into scratch ([#3216](https://github.com/substrate-systems/evermatter/issues/3216)) ([89d81a9](https://github.com/substrate-systems/evermatter/commit/89d81a9bd175f284f96da6a6ab466c0312988cf2))
* **compat:** move evermatter-hooks installs and word the Codex sign-in step ([#3232](https://github.com/substrate-systems/evermatter/issues/3232)) ([9a0d8a7](https://github.com/substrate-systems/evermatter/commit/9a0d8a702cd99484f3cc0de7a76eda085ce80829))
* **curation:** ignore other profiles as evidence and count same-day dates; archive domain profiles ([#3212](https://github.com/substrate-systems/evermatter/issues/3212)) ([e5c486c](https://github.com/substrate-systems/evermatter/commit/e5c486c7d2e9b649f9d3d584e897d6937c2a758a))
* **lexstore:** leave a promoted worker's lag to its owed catalogue heal ([#3203](https://github.com/substrate-systems/evermatter/issues/3203)) ([4b2847d](https://github.com/substrate-systems/evermatter/commit/4b2847d3cca38159a868c62158d443a8d836f75c))
* **media:** walk the offload scan without holding the mutation boundary ([#3222](https://github.com/substrate-systems/evermatter/issues/3222)) ([f4dc75b](https://github.com/substrate-systems/evermatter/commit/f4dc75b6248f82521409f892f99e39009d81d030))
* **observe:** say which fields a compact observation refuses, and how to retry ([#3220](https://github.com/substrate-systems/evermatter/issues/3220)) ([26a1cc3](https://github.com/substrate-systems/evermatter/commit/26a1cc3748cb4613a262f17c9bdda4624b8fcecd))
* **plugins:** name the editions Evermatter and Evermatter (self-hosted) and fit claude.ai limits ([#3210](https://github.com/substrate-systems/evermatter/issues/3210)) ([540dc0b](https://github.com/substrate-systems/evermatter/commit/540dc0be5ac462c405f522e66ae238caa71ad705))
* **recall:** rank task leads by the fused ranking search uses ([#3238](https://github.com/substrate-systems/evermatter/issues/3238)) ([9949682](https://github.com/substrate-systems/evermatter/commit/9949682e4a2b0af12d4bc58f3a9e67dd74e3d0c7))
* **release-notes:** register the notice file's temp name and pin Home's call names ([#3250](https://github.com/substrate-systems/evermatter/issues/3250)) ([b7d5490](https://github.com/substrate-systems/evermatter/commit/b7d5490941ee00f1cc89e51af404c732e79284c1))
* **release:** keep release-please's log lines out of the schedule decision ([#3215](https://github.com/substrate-systems/evermatter/issues/3215)) ([a4fd282](https://github.com/substrate-systems/evermatter/commit/a4fd2829bfaf2ab0995533accb73768aa507984f))


### Performance

* **release:** build the standard images beside the cloud images ([#3225](https://github.com/substrate-systems/evermatter/issues/3225)) ([5400834](https://github.com/substrate-systems/evermatter/commit/5400834d50bfa8b534995b31705e056c3eb0d32f))

## [0.204.0](https://github.com/substrate-systems/evermatter/compare/v0.203.0...v0.204.0) (2026-11-25)


### Features

* **media:** recover capture dates from file names and matching originals, with a recorded date source ([#3189](https://github.com/substrate-systems/evermatter/issues/3189)) ([3625de6](https://github.com/substrate-systems/evermatter/commit/3625de6d3f8f312c9f2179ce1072f5ef9f5e919d))


### Bug Fixes

* **release:** hold the Full-evidence dispatch while a cut is open ([#3194](https://github.com/substrate-systems/evermatter/issues/3194)) ([f00f14f](https://github.com/substrate-systems/evermatter/commit/f00f14f282abc609405d77e67f2510e104e306c9))

## [0.203.0](https://github.com/substrate-systems/evermatter/compare/v0.202.0...v0.203.0) (2026-11-25)


### Features

* **compat:** accept both the exomem and evermatter agent names ([#3186](https://github.com/substrate-systems/evermatter/issues/3186)) ([72c0514](https://github.com/substrate-systems/evermatter/commit/72c0514ac27ddc46d386ad4909576e1c8db5245e))
* **evidence:** keep a shared proof file in one call, with its caption, and never a card number ([#3165](https://github.com/substrate-systems/evermatter/issues/3165)) ([743ae94](https://github.com/substrate-systems/evermatter/commit/743ae94a930548a1cf2aa12498ae207629d62b54))
* **search:** let an agent restrict a search to pictures ([#3163](https://github.com/substrate-systems/evermatter/issues/3163)) ([4c7d698](https://github.com/substrate-systems/evermatter/commit/4c7d698243dcd967fb42fb09672d533910f5e6a4))
* **skill:** ask for recall on the user's own subjects in the skill description ([#3167](https://github.com/substrate-systems/evermatter/issues/3167)) ([c0b0620](https://github.com/substrate-systems/evermatter/commit/c0b0620f900bd91c8d145d1e149cc4838be0ab2b))
* **skills:** name every skill and collection an overflowing catalogue cannot list ([#3188](https://github.com/substrate-systems/evermatter/issues/3188)) ([0db4a4b](https://github.com/substrate-systems/evermatter/commit/0db4a4bb40b4b53971438ac17400222c8b925e13))


### Bug Fixes

* **ci:** run the Full-evidence check when its window variable is unset ([#3183](https://github.com/substrate-systems/evermatter/issues/3183)) ([c057834](https://github.com/substrate-systems/evermatter/commit/c05783493777e36a542156da0e6be5cfa2a66510))
* **records:** list the allowed values when a field is outside its enum ([#3187](https://github.com/substrate-systems/evermatter/issues/3187)) ([41f15a2](https://github.com/substrate-systems/evermatter/commit/41f15a2204a81c15dc06346d45a959159a2addb3))
* **records:** read a withheld child column, child table or saved view as missing ([#3176](https://github.com/substrate-systems/evermatter/issues/3176)) ([02ae09a](https://github.com/substrate-systems/evermatter/commit/02ae09a9dc6c4fecfd593d5ccd68c000a1391f11))
* **release:** check the native image licences on the runner's platform ([#3178](https://github.com/substrate-systems/evermatter/issues/3178)) ([28b7739](https://github.com/substrate-systems/evermatter/commit/28b7739360bf783ddd4aac884e40e093947a79f1))
* **release:** observe PyPI long enough for a new project ([#3179](https://github.com/substrate-systems/evermatter/issues/3179)) ([795bc8d](https://github.com/substrate-systems/evermatter/commit/795bc8df54b06dc96b41e466dd5d103ba633b8ee))
* **tools:** close the gaps left in refused tool calls ([#3172](https://github.com/substrate-systems/evermatter/issues/3172)) ([8ddc38e](https://github.com/substrate-systems/evermatter/commit/8ddc38ea02de08071f4e55425e1119cbe90f4867))
* **writes:** let a stop end a queued save's replay promptly ([#3162](https://github.com/substrate-systems/evermatter/issues/3162)) ([13a6f98](https://github.com/substrate-systems/evermatter/commit/13a6f98a63ebfe4642a8babe8e5025fd39469771))


### Performance

* **lexstore:** keep the statistics base for a vault-sized corpus ([#3171](https://github.com/substrate-systems/evermatter/issues/3171)) ([222128a](https://github.com/substrate-systems/evermatter/commit/222128a243f1008e9b79deff6ea5555e202bdf08))
* **lexstore:** make a rebuild after a write cost the change ([#3177](https://github.com/substrate-systems/evermatter/issues/3177)) ([f414bda](https://github.com/substrate-systems/evermatter/commit/f414bda3203919f799c5f253268bdfc12f9d1317))
* **release:** cut from the newest fully tested commit ([#3180](https://github.com/substrate-systems/evermatter/issues/3180)) ([e63f1ef](https://github.com/substrate-systems/evermatter/commit/e63f1ef33a07748064bedc8c01856a37ca97d549))
* **store:** admit store-mode writes without the graph handoff after a restart ([#3145](https://github.com/substrate-systems/evermatter/issues/3145)) ([9110f1b](https://github.com/substrate-systems/evermatter/commit/9110f1bf4ec68dc8dd04d94f289ce61aba14dc9b))

## [0.202.0](https://github.com/substrate-systems/evermatter/compare/v0.201.0...v0.202.0) (2026-11-24)

[This release](docs/licensing/licence-change.md) renamed Exomem to Evermatter
and changed the licence for the server, CLI and container images to FSL-1.1-ALv2.

### ⚠ BREAKING CHANGES

* **licensing:** license the server, CLI and images under FSL-1.1-ALv2 ([#3130](https://github.com/substrate-systems/evermatter/issues/3130))

### Features

* **cloud-rehearsal:** rehearse the automatic cell rollout end to end ([#2858](https://github.com/substrate-systems/evermatter/issues/2858)) ([00b9604](https://github.com/substrate-systems/evermatter/commit/00b9604a4b62bd73354a082e8a80ea4942a1059d))
* **cloud:** relay the gateway's service notice in MCP results ([#3114](https://github.com/substrate-systems/evermatter/issues/3114)) ([6cf3980](https://github.com/substrate-systems/evermatter/commit/6cf3980c87726d709e66af6d9f55f598c4e2eeb5))
* **cloud:** serve and accept more than one public gateway hostname ([#3136](https://github.com/substrate-systems/evermatter/issues/3136)) ([49b7e12](https://github.com/substrate-systems/evermatter/commit/49b7e123963351c4b8da2152ca2b5423251cf61b))
* **licensing:** license the server, CLI and images under FSL-1.1-ALv2 ([#3130](https://github.com/substrate-systems/evermatter/issues/3130)) ([49da4f4](https://github.com/substrate-systems/evermatter/commit/49da4f42030b91916953a89545b480340b398bfe))
* **licensing:** remove third-party strong copyleft from the product and its images ([#3108](https://github.com/substrate-systems/evermatter/issues/3108)) ([1deea8b](https://github.com/substrate-systems/evermatter/commit/1deea8b2537fc940481590fe066619e12e3cd577))
* **mcp:** ask clients without hooks to recall per subject, even mid-conversation ([#3124](https://github.com/substrate-systems/evermatter/issues/3124)) ([66cf260](https://github.com/substrate-systems/evermatter/commit/66cf260cce6b431223ed15c65c380be7fbe77893))
* **names:** find pages whose file name no longer follows their title ([#3103](https://github.com/substrate-systems/evermatter/issues/3103)) ([68fc8db](https://github.com/substrate-systems/evermatter/commit/68fc8db2f33c11b02553d69a4424ad5aeaa34b24))
* rename the product to Evermatter on its external surfaces ([#3123](https://github.com/substrate-systems/evermatter/issues/3123)) ([813dbfe](https://github.com/substrate-systems/evermatter/commit/813dbfe8d7562a66c0f13189eb7047aaee4c32d2))
* **store:** acknowledge saves at the commit, and let reads wait for their rows ([#3100](https://github.com/substrate-systems/evermatter/issues/3100)) ([bb8893f](https://github.com/substrate-systems/evermatter/commit/bb8893f0f9b464667b0c5abca96399efb575cd6b))
* **units:** supersede, assess and link one claim inside a note ([#3143](https://github.com/substrate-systems/evermatter/issues/3143)) ([41276ad](https://github.com/substrate-systems/evermatter/commit/41276addfa75e045841a9380f212a267ede87096))


### Bug Fixes

* **activation:** keep legacy pages grandfathered after an exomem_id stamp ([#3161](https://github.com/substrate-systems/evermatter/issues/3161)) ([ca16019](https://github.com/substrate-systems/evermatter/commit/ca16019cd13650ec0f08979cbf6a282b74d26ec5))
* **cloud-deploy:** fail a re-run while the rollout is paused ([#3151](https://github.com/substrate-systems/evermatter/issues/3151)) ([15a89af](https://github.com/substrate-systems/evermatter/commit/15a89af83850e6ecafb57b26b0c43fd2880c38ef))
* follow the Evermatter rename in tests and diagnostics ([#3144](https://github.com/substrate-systems/evermatter/issues/3144)) ([5001574](https://github.com/substrate-systems/evermatter/commit/500157496d895fbea13aff012271e9ea22a944d1))
* **graph:** leave barrier debt the queue owns to the queue ([#3157](https://github.com/substrate-systems/evermatter/issues/3157)) ([da8518a](https://github.com/substrate-systems/evermatter/commit/da8518a6d1d6af7baf3a8893e82c3943a1ad1a44))
* **graph:** let a stop end start-up graph validation at the next page ([#3135](https://github.com/substrate-systems/evermatter/issues/3135)) ([f3d14fc](https://github.com/substrate-systems/evermatter/commit/f3d14fcd16aca2d0e188dafc468afb9fbeb49bdc))
* **graph:** let a whole-vault rebuild wait out a brief deferred-index lock ([#3121](https://github.com/substrate-systems/evermatter/issues/3121)) ([01f93f7](https://github.com/substrate-systems/evermatter/commit/01f93f7869573a825890ad18f17724c21c09367f))
* **licensing:** quiet LGPL in the image licence check and halve the OCR render peak ([#3116](https://github.com/substrate-systems/evermatter/issues/3116)) ([3d28e8c](https://github.com/substrate-systems/evermatter/commit/3d28e8cf893e663b60172a1abf938a704bbaebbd))
* **recall:** offer store collections from the service's background index build ([#3111](https://github.com/substrate-systems/evermatter/issues/3111)) ([63644d2](https://github.com/substrate-systems/evermatter/commit/63644d26829ad0987df7b609501f6ac23309f42c))
* **release:** keep a foreign commit visible after a rolled-back write ([#3141](https://github.com/substrate-systems/evermatter/issues/3141)) ([553d760](https://github.com/substrate-systems/evermatter/commit/553d760da08ea1e73d45672dfe3c73eb165d90e5))
* **release:** verify each release against the repository that built it ([#3160](https://github.com/substrate-systems/evermatter/issues/3160)) ([380bdee](https://github.com/substrate-systems/evermatter/commit/380bdee7a672fc0d9a3cc7a5eb8728ee34efbac7))
* **relocate:** refuse a moved page only for the debt the move adds ([#3120](https://github.com/substrate-systems/evermatter/issues/3120)) ([2cbdf41](https://github.com/substrate-systems/evermatter/commit/2cbdf4150709a46a73a00249536d7a81c3276fc0))
* **runtime:** keep the recall registry through a slow watcher seed ([#3155](https://github.com/substrate-systems/evermatter/issues/3155)) ([d64a458](https://github.com/substrate-systems/evermatter/commit/d64a458a5853dbd4c86af36240b8604395179a6c))
* **storage:** charge only an original's own pages to its derived room ([#3126](https://github.com/substrate-systems/evermatter/issues/3126)) ([12ecb7f](https://github.com/substrate-systems/evermatter/commit/12ecb7f41f68eef769acd8f8dc70a6ab512f6b1d))
* **tools:** name what to change in refused tool calls ([#3159](https://github.com/substrate-systems/evermatter/issues/3159)) ([240e28b](https://github.com/substrate-systems/evermatter/commit/240e28bfc95ee79b1ce3ccfa908ccc721a7e582e))
* **writes:** start the write intake before activation's start-up waits ([#3149](https://github.com/substrate-systems/evermatter/issues/3149)) ([9ba9501](https://github.com/substrate-systems/evermatter/commit/9ba95010af5e8a8e8c89ec9538fc5a7330b29b87))


### Performance

* **recall:** reread only changed dataset cards after a write ([#3079](https://github.com/substrate-systems/evermatter/issues/3079)) ([d702c8a](https://github.com/substrate-systems/evermatter/commit/d702c8a1a29cd11613a9d3fc3ac2e336a1a9b330))
* **store:** keep collection view decisions across vault commits ([#3132](https://github.com/substrate-systems/evermatter/issues/3132)) ([9720da1](https://github.com/substrate-systems/evermatter/commit/9720da1b2a262a54354895fc03bd6f1cf63eb8e2))

## [0.201.0](https://github.com/Artexis10/exomem/compare/v0.200.0...v0.201.0) (2026-11-23)


### Features

* **activation:** select user methods with a bounded judgment, carry their contract, report use ([#3056](https://github.com/Artexis10/exomem/issues/3056)) ([38af4dd](https://github.com/Artexis10/exomem/commit/38af4ddc14a0a67d7f8a2a4b00493223c8fe329f))
* **activation:** show the agent its skills and collections, and let it decide ([#3098](https://github.com/Artexis10/exomem/issues/3098)) ([ec08c68](https://github.com/Artexis10/exomem/commit/ec08c68f8e70055e266f4f8e1eb2b05f31fad69a))
* **cloud:** route cell discovery on the Cloud host to the gateway ([#3113](https://github.com/Artexis10/exomem/issues/3113)) ([bde442e](https://github.com/Artexis10/exomem/commit/bde442eb504aadd15af4dce54dc06b9325f9e0f3))
* **curation:** relocate a set of pages with one approval ([#3086](https://github.com/Artexis10/exomem/issues/3086)) ([c0debc7](https://github.com/Artexis10/exomem/commit/c0debc7aed2b3082e69327b8cf1a1d4845523cc3))
* **media:** reconcile owner storage protection ([#3082](https://github.com/Artexis10/exomem/issues/3082)) ([a8fa776](https://github.com/Artexis10/exomem/commit/a8fa7768a1a22888adc4559988ff7d00bdf07660))
* **media:** store encrypted original replicas in Backblaze B2 ([#3094](https://github.com/Artexis10/exomem/issues/3094)) ([d1837b8](https://github.com/Artexis10/exomem/commit/d1837b839b888d07618b3d47e36e12474a2a6047))
* **records:** capture recurring structured work automatically, within server bounds ([#3072](https://github.com/Artexis10/exomem/issues/3072)) ([12111f8](https://github.com/Artexis10/exomem/commit/12111f8c18727d2ac78cd185955dd8ee106ecb81))
* **store:** derive a governed write's rows after it releases the vault boundary ([#3084](https://github.com/Artexis10/exomem/issues/3084)) ([e85d208](https://github.com/Artexis10/exomem/commit/e85d208bf41c6ed38de9ba28291023ca567d85a3))
* **upload:** resume large personal Source handoffs ([#3026](https://github.com/Artexis10/exomem/issues/3026)) ([b8b26d8](https://github.com/Artexis10/exomem/commit/b8b26d8aa711d935be0d4c0fff40c25f398ded44))
* **writes:** name failed queued saves in the owner's next save reply ([#3092](https://github.com/Artexis10/exomem/issues/3092)) ([6c1eb84](https://github.com/Artexis10/exomem/commit/6c1eb84b37763c448c3d852c9b3dc85d29190953))
* **writes:** queue a busy save durably and apply it once instead of refusing it ([#3054](https://github.com/Artexis10/exomem/issues/3054)) ([fae7aee](https://github.com/Artexis10/exomem/commit/fae7aeee4ec6aaf8f27cdb44d8cd052590853a52))


### Bug Fixes

* **activation:** keep the recall_context description under its ceiling ([#3110](https://github.com/Artexis10/exomem/issues/3110)) ([31cb851](https://github.com/Artexis10/exomem/commit/31cb851bae985fc954b54b06752ed0ab59cc08ea))
* **egress:** redact a withheld path that ends a sentence when the census is unpublished ([#3088](https://github.com/Artexis10/exomem/issues/3088)) ([e10e610](https://github.com/Artexis10/exomem/commit/e10e610daf281ba0162d38cc5431f633efcbecfd))
* **egress:** restore one store request per command after [#2997](https://github.com/Artexis10/exomem/issues/2997) ([#3087](https://github.com/Artexis10/exomem/issues/3087)) ([972ae70](https://github.com/Artexis10/exomem/commit/972ae70cd3e204703d47b43a3e906e35d697e029))
* **hooks:** tell the user when Exomem is disconnected instead of skipping capture ([#3109](https://github.com/Artexis10/exomem/issues/3109)) ([ece86ca](https://github.com/Artexis10/exomem/commit/ece86caabb8156303e01886aef02407547fd48e8))
* **inventory:** read again a raw input that a commit replaced during its read ([#3107](https://github.com/Artexis10/exomem/issues/3107)) ([f08b1d8](https://github.com/Artexis10/exomem/commit/f08b1d88882808cb347e96593acd14004ec412d5))
* **media:** keep file writes working when the media ledger is corrupt ([#3090](https://github.com/Artexis10/exomem/issues/3090)) ([a8d0792](https://github.com/Artexis10/exomem/commit/a8d079229ebdfafdc0dde59a9cbb71c5ee7f70d4))
* **service:** start a promoted worker's collection store after its graph proof ([#3093](https://github.com/Artexis10/exomem/issues/3093)) ([3412d8c](https://github.com/Artexis10/exomem/commit/3412d8c59aa839bafd93aff7791ea30e6b54ff64))
* **sources:** keep a missing custody target out of the repair refusal text ([#3096](https://github.com/Artexis10/exomem/issues/3096)) ([5f4f2a9](https://github.com/Artexis10/exomem/commit/5f4f2a9bc784e4c35e8796ce6eebdd1fa1d51779))
* **sources:** page large reclassification previews and reuse verified receipt evidence ([#2997](https://github.com/Artexis10/exomem/issues/2997)) ([7b68513](https://github.com/Artexis10/exomem/commit/7b68513395f718f35d40f26f5ba7dea3df187f00))
* **store:** catch up queued graph work before a migration stages ([#3106](https://github.com/Artexis10/exomem/issues/3106)) ([3300d17](https://github.com/Artexis10/exomem/commit/3300d1763189c2a34abc6205b4acb7218b6573dd))
* **store:** make the recall projection live before a migration drains graph work ([#3112](https://github.com/Artexis10/exomem/issues/3112)) ([55a799e](https://github.com/Artexis10/exomem/commit/55a799ea3ab4559f8266652cf321f6bdcdd16fa7))
* **store:** restore main CI after the derivation queue ([#3099](https://github.com/Artexis10/exomem/issues/3099)) ([5e0c579](https://github.com/Artexis10/exomem/commit/5e0c5796ad7558a5df014807a98b831b67f10686))
* **upload:** release a parked session whose expiry falls between two clock reads ([#3104](https://github.com/Artexis10/exomem/issues/3104)) ([00d471d](https://github.com/Artexis10/exomem/commit/00d471d3290e279d1731af300b9fe944c0744283))
* **vault-store:** start a store-mode service before its writer migrates the store ([#3068](https://github.com/Artexis10/exomem/issues/3068)) ([6d1e7ba](https://github.com/Artexis10/exomem/commit/6d1e7ba79c1917985d6f05175ead5e796b805794))
* **vault:** reread a guarded file that a concurrent commit replaced during the read ([#3102](https://github.com/Artexis10/exomem/issues/3102)) ([b94b137](https://github.com/Artexis10/exomem/commit/b94b1370a7c896d429ffa9065fefdc689973ace0))
* **writes:** keep the busy refusal for protocol steps of a queueable command ([#3089](https://github.com/Artexis10/exomem/issues/3089)) ([fd3eb4b](https://github.com/Artexis10/exomem/commit/fd3eb4b2d3787be448cf063da34d80e7f759261a))


### Performance

* **admission:** keep store-mode corpus verdicts from one save to the next ([#3080](https://github.com/Artexis10/exomem/issues/3080)) ([977a3d5](https://github.com/Artexis10/exomem/commit/977a3d5055e3694e5f5d0f301d9d99e68a64d36c))
* **curation:** hold the vault boundary only at each step's canonical writes ([#3057](https://github.com/Artexis10/exomem/issues/3057)) ([59e5f56](https://github.com/Artexis10/exomem/commit/59e5f561d7447e7edc9b6d278fbd0a86be78fbfc))
* **egress:** end literal spans anywhere in trailing full stops, and scan without tail copies ([#3091](https://github.com/Artexis10/exomem/issues/3091)) ([a9a0fed](https://github.com/Artexis10/exomem/commit/a9a0fed4432be52c4fa9409e7c7f6f6f954b8d0d))
* **passages:** read lexical candidates in the dense snapshot and name them from a table ([#3073](https://github.com/Artexis10/exomem/issues/3073)) ([c4ac9e3](https://github.com/Artexis10/exomem/commit/c4ac9e3f5841b6c519c4ce5748bed36eda461830))
* **search:** encode a page query on its own lane, not behind bulk encodes or model loads ([#3066](https://github.com/Artexis10/exomem/issues/3066)) ([86951c6](https://github.com/Artexis10/exomem/commit/86951c6dd5f6002c31299f07f56131f8f9b3559d))
* **writes:** shorten a queued save's commit-marker hold, keep an uncertain replay's identity, and cap a resend's wait ([#3078](https://github.com/Artexis10/exomem/issues/3078)) ([f45180a](https://github.com/Artexis10/exomem/commit/f45180ae44fee6556804e0c23c634283bbf03d04))

## [0.200.0](https://github.com/Artexis10/exomem/compare/v0.199.0...v0.200.0) (2026-11-22)


### Features

* **cloud:** verify retained restic backup packs ([#3030](https://github.com/Artexis10/exomem/issues/3030)) ([86e5db9](https://github.com/Artexis10/exomem/commit/86e5db9922237d7d14feef403ec7805a3c948ee2))
* **media:** evict personal originals to a declared disk ([#3025](https://github.com/Artexis10/exomem/issues/3025)) ([c83d34b](https://github.com/Artexis10/exomem/commit/c83d34b7a24217c975cfcf76e1c71aa20ea996e2))
* **media:** select speaker labels per recording ([#3033](https://github.com/Artexis10/exomem/issues/3033)) ([63ed9be](https://github.com/Artexis10/exomem/commit/63ed9be340a2a52a9b2aa7fe229245bb95acc480))


### Bug Fixes

* **audit:** scope the custody-only corpus read to custody-marked Sources ([#3043](https://github.com/Artexis10/exomem/issues/3043)) ([e0a20d4](https://github.com/Artexis10/exomem/commit/e0a20d4ef75391987f5ae51ef948971e6fdecc04))
* **brief:** close the scorer review follow-ups and record the release proof ([#3035](https://github.com/Artexis10/exomem/issues/3035)) ([4011a0e](https://github.com/Artexis10/exomem/commit/4011a0e71530f70fd0281d3473e347a0c25a25a3))
* **collection-store:** release a view that an earlier store instance rendered ([#3047](https://github.com/Artexis10/exomem/issues/3047)) ([cfb27c9](https://github.com/Artexis10/exomem/commit/cfb27c96d0797d64f60e16032160ab407c41c5b7))
* **graph:** drop a fatal-family fence left behind by an older release ([#3053](https://github.com/Artexis10/exomem/issues/3053)) ([aa71b91](https://github.com/Artexis10/exomem/commit/aa71b91aa4e90c272820f5ade4c77dffc9955650))
* **graph:** preserve startup proof and scoped repair across upgrades ([#3010](https://github.com/Artexis10/exomem/issues/3010)) ([eb54572](https://github.com/Artexis10/exomem/commit/eb54572e2c32cfb37736e0a7a721d280a5b03b61))
* **lexstore:** re-queue a catch-up that a write outran before its proof ([#3059](https://github.com/Artexis10/exomem/issues/3059)) ([4accb37](https://github.com/Artexis10/exomem/commit/4accb37ecb2f3c3156e1d1837e73a586c4a8a4ee))
* **outcome:** run the planted suite on the typed tool surface ([#3060](https://github.com/Artexis10/exomem/issues/3060)) ([bc82732](https://github.com/Artexis10/exomem/commit/bc8273213eae9303c10d4ffc219143cfc89ac606))
* **plugin:** pass --client claude to the continuation checkpoint hooks ([#3040](https://github.com/Artexis10/exomem/issues/3040)) ([620781f](https://github.com/Artexis10/exomem/commit/620781f711233acde995fe21289ce66ba057f695))
* **search:** keep dataset values searchable after a card read fails at start-up ([#3044](https://github.com/Artexis10/exomem/issues/3044)) ([b8087f7](https://github.com/Artexis10/exomem/commit/b8087f724e9be77087f7e2affd229346b549e89a))


### Performance

* **lexical:** keep BM25 first-seen order incrementally after a write ([#3048](https://github.com/Artexis10/exomem/issues/3048)) ([8e78313](https://github.com/Artexis10/exomem/commit/8e78313441d9947366a8f92dae7f1c39dc243096))
* **passages:** rank lexical passage candidates from the terms index alone ([#3039](https://github.com/Artexis10/exomem/issues/3039)) ([6cec0dd](https://github.com/Artexis10/exomem/commit/6cec0dd2af2079b1e2224414baeb03fe14a8b3f5))
* **store:** stop re-deciding every view on each owner save ([#3055](https://github.com/Artexis10/exomem/issues/3055)) ([93a1e75](https://github.com/Artexis10/exomem/commit/93a1e75015881982678fbd4bf23d82b1262f2e15))
* **upload:** run an upload's derived fan-out after it releases the vault boundary ([#3052](https://github.com/Artexis10/exomem/issues/3052)) ([fcb88df](https://github.com/Artexis10/exomem/commit/fcb88dfc49329e7ba7ffea7cd99f5d4522b9f759))

## [0.199.0](https://github.com/Artexis10/exomem/compare/v0.198.0...v0.199.0) (2026-11-22)


### Features

* **passages:** fuse lexical ranking with dense similarity in passage search ([#3031](https://github.com/Artexis10/exomem/issues/3031)) ([25c9f1e](https://github.com/Artexis10/exomem/commit/25c9f1e959ff3d4327c6cb425fb89bb4bf28b3b1))


### Bug Fixes

* **curation:** count a preference saved later on the profile's own day ([#3038](https://github.com/Artexis10/exomem/issues/3038)) ([de39e53](https://github.com/Artexis10/exomem/commit/de39e5319ec4a99efaa6e6be0ec7952ea385d526))
* **positions:** report a cut-short task discovery as unavailable or partial ([#3029](https://github.com/Artexis10/exomem/issues/3029)) ([f9bbcd1](https://github.com/Artexis10/exomem/commit/f9bbcd1ba58063dd25e480b965881501641b538d))
* **release:** land cuts without manual retries and stop waiting on latency suites ([#3036](https://github.com/Artexis10/exomem/issues/3036)) ([9421ca5](https://github.com/Artexis10/exomem/commit/9421ca5337d8d208618e81f1d01ae3f20ac1c818))

## [0.198.0](https://github.com/Artexis10/exomem/compare/v0.197.0...v0.198.0) (2026-11-22)


### Features

* **media-replicas:** verify stored replicas on a cycle, quarantine and copy again ([#2978](https://github.com/Artexis10/exomem/issues/2978)) ([c91290c](https://github.com/Artexis10/exomem/commit/c91290ce3e541071c1097c540c92333823311def))
* **media:** persist governed previews ([#3016](https://github.com/Artexis10/exomem/issues/3016)) ([14f3f3d](https://github.com/Artexis10/exomem/commit/14f3f3db648324d395fca019f128cedaddde49c0))
* **records:** retract a store-backed row from current state, keeping its history (store schema 19) ([#2988](https://github.com/Artexis10/exomem/issues/2988)) ([d9c3727](https://github.com/Artexis10/exomem/commit/d9c37275500446f808997c8b82d397b1541ce316))


### Performance

* **governance:** avoid resolving page version IDs as file paths ([#3019](https://github.com/Artexis10/exomem/issues/3019)) ([cb3f040](https://github.com/Artexis10/exomem/commit/cb3f0401da43d8dd657c89673b72fabc9012d4d2))

## [0.197.0](https://github.com/Artexis10/exomem/compare/v0.196.0...v0.197.0) (2026-11-22)


### Features

* **exomem:** retrieve timed Source passages and replay file imports ([#3003](https://github.com/Artexis10/exomem/issues/3003)) ([9e2a0ee](https://github.com/Artexis10/exomem/commit/9e2a0eeda7ad5483a5213e1ee0ffea404110cc82))


### Bug Fixes

* **rehearsal:** require a triggered kill on a warm writer ([#3014](https://github.com/Artexis10/exomem/issues/3014)) ([c6009d9](https://github.com/Artexis10/exomem/commit/c6009d94af505cb5bbdc81df57c92720056d6fd1))


### Performance

* **vault-store:** reduce served save overhead ([#3013](https://github.com/Artexis10/exomem/issues/3013)) ([52f58c6](https://github.com/Artexis10/exomem/commit/52f58c658184745512e100e405f38ba3b51055c0))

## [0.196.0](https://github.com/Artexis10/exomem/compare/v0.195.0...v0.196.0) (2026-11-21)


### Features

* **capture:** save each claim at its true strength, with the full rule outside the hook's block ([#2985](https://github.com/Artexis10/exomem/issues/2985)) ([1e667b9](https://github.com/Artexis10/exomem/commit/1e667b9545db9a4bedcbe0f4ac5df7728140f811))
* **positions:** lead the first answer with the person's recorded position ([#2991](https://github.com/Artexis10/exomem/issues/2991)) ([210a251](https://github.com/Artexis10/exomem/commit/210a251a577eefe9f769342d39c6437ed303e3cd))
* **vault-store:** release opt-in store mode ([#3000](https://github.com/Artexis10/exomem/issues/3000)) ([ca88a9d](https://github.com/Artexis10/exomem/commit/ca88a9d54601114c30eef477b2e10cb07011c804))


### Bug Fixes

* **audit:** limit pointer checks to source and evidence cards ([#2995](https://github.com/Artexis10/exomem/issues/2995)) ([f7c7811](https://github.com/Artexis10/exomem/commit/f7c7811fe9c6b65b7853b8b41955ca0e27674741))
* **mcp:** show readable titles in write summaries ([#3002](https://github.com/Artexis10/exomem/issues/3002)) ([287d089](https://github.com/Artexis10/exomem/commit/287d0895164e78938f41b77d977c00de675e0aa6))
* **media:** report whether image OCR retained text ([#2994](https://github.com/Artexis10/exomem/issues/2994)) ([a8152e5](https://github.com/Artexis10/exomem/commit/a8152e5620afab984ed7228a5d61ce935f6d616d))
* **recall:** keep catalogue lock waits within the request budget ([#3001](https://github.com/Artexis10/exomem/issues/3001)) ([1040f70](https://github.com/Artexis10/exomem/commit/1040f70ee0df5592fa6a973e651530bde950fa86))
* **recall:** keep connection reasons within release bounds ([#2951](https://github.com/Artexis10/exomem/issues/2951)) ([4321a00](https://github.com/Artexis10/exomem/commit/4321a005d8fdff37423b33932d072337e47b80ce))
* **records:** resolve capture method links without a Markdown suffix ([#3009](https://github.com/Artexis10/exomem/issues/3009)) ([ee869c4](https://github.com/Artexis10/exomem/commit/ee869c4849acf8b4ad80ec6594a06e7ac473836d))
* **vault-store:** guard top index write-backs with the stored bytes ([#3004](https://github.com/Artexis10/exomem/issues/3004)) ([8091430](https://github.com/Artexis10/exomem/commit/8091430d2384a15ec0be3b6f41dffff800975729))


### Performance

* **media:** keep model work and fan-out out of the background media boundary holds ([#3008](https://github.com/Artexis10/exomem/issues/3008)) ([9add2fc](https://github.com/Artexis10/exomem/commit/9add2fca65bf65d37a682a712c522008f79fdf68))
* **media:** reuse the CUDA diarizer in WSL2 ([#2999](https://github.com/Artexis10/exomem/issues/2999)) ([96b772b](https://github.com/Artexis10/exomem/commit/96b772be87b0687367f4a584e6642f4e25f65137))
* **upload:** stage upload bytes before the boundary, install by rename ([#2989](https://github.com/Artexis10/exomem/issues/2989)) ([85d7b98](https://github.com/Artexis10/exomem/commit/85d7b98efd7fb90037a1418edc6a0b0f9197a90b))
* **vault-store:** a save keeps the corpus and the writer resolver resident ([#2981](https://github.com/Artexis10/exomem/issues/2981)) ([fbfe8df](https://github.com/Artexis10/exomem/commit/fbfe8df99551e13456850196d82c5a02d283b068))
* **vault-store:** share save census and count index rows ([#3006](https://github.com/Artexis10/exomem/issues/3006)) ([f7d5f52](https://github.com/Artexis10/exomem/commit/f7d5f520a9b93a1bc6065a72e3dcd59d3e2a5235))

## [0.195.0](https://github.com/Artexis10/exomem/compare/v0.194.0...v0.195.0) (2026-11-21)


### Features

* **capture-nudge:** deliver the capture reminder on the next prompt (opt-in) ([#2986](https://github.com/Artexis10/exomem/issues/2986)) ([8ff42b7](https://github.com/Artexis10/exomem/commit/8ff42b707e23b4b42da037f7d9c22212bdf62976))


### Bug Fixes

* **agent:** stop agents misreading empty recall arrays, stub excerpts and the read-only rule ([#2980](https://github.com/Artexis10/exomem/issues/2980)) ([4958bbd](https://github.com/Artexis10/exomem/commit/4958bbd4132dc7e19e9aca84b441931fade369f4))
* **backup:** keep the governance store in vault backups ([#2975](https://github.com/Artexis10/exomem/issues/2975)) ([1bd28ac](https://github.com/Artexis10/exomem/commit/1bd28acf1ac371572f740ab42bebc9d9b0298f42))

## [0.194.0](https://github.com/Artexis10/exomem/compare/v0.193.0...v0.194.0) (2026-11-21)


### Features

* **backup:** back up a personal vault with restic, check it and prove restores ([#2968](https://github.com/Artexis10/exomem/issues/2968)) ([bcf8f8a](https://github.com/Artexis10/exomem/commit/bcf8f8a577b1c4d93f46942ad6ec4d318063a65f))
* **capture:** save held views, open questions and settled values ([#2953](https://github.com/Artexis10/exomem/issues/2953)) ([991d329](https://github.com/Artexis10/exomem/commit/991d3299e071e17fa09475f6c527713665fdf893))
* **media:** index capture date and place for photos and videos, withheld per original ([#2961](https://github.com/Artexis10/exomem/issues/2961)) ([6f2a8fa](https://github.com/Artexis10/exomem/commit/6f2a8fab6cfe64171773623d77b068a928639c10))
* **media:** keep verified replicas of originals in several declared stores ([#2954](https://github.com/Artexis10/exomem/issues/2954)) ([f529d96](https://github.com/Artexis10/exomem/commit/f529d96d6d8f46a3527ea5ed750ca7638fba3081))
* **sources:** keep the files a user hands the agent, and fix Source capture gaps ([#2938](https://github.com/Artexis10/exomem/issues/2938)) ([493b6a7](https://github.com/Artexis10/exomem/commit/493b6a733b00ec735b7d694dd03122381cdabe15))


### Bug Fixes

* **egress:** clear a hit's borrowed content when its source page is withheld ([#2955](https://github.com/Artexis10/exomem/issues/2955)) ([30d0e71](https://github.com/Artexis10/exomem/commit/30d0e718a6d8627f4d8e38b0fc187ed14fe46683))
* **records:** resolve collection titles when served, name the id edit takes, and close the import hardening change ([#2965](https://github.com/Artexis10/exomem/issues/2965)) ([29cea43](https://github.com/Artexis10/exomem/commit/29cea43c60e71e89449deafa640c62a606c20119))
* **sources:** let an agent correct a mislabelled Source from what it reads ([#2974](https://github.com/Artexis10/exomem/issues/2974)) ([7766c48](https://github.com/Artexis10/exomem/commit/7766c48d61ed04c06e42d01cf9acff7bca8b9561))


### Performance

* **passage-evidence:** hold passage search under concurrent callers ([#2963](https://github.com/Artexis10/exomem/issues/2963)) ([42fe397](https://github.com/Artexis10/exomem/commit/42fe39714f594d2f5c741537f782d13d01298a78))
* **passage-evidence:** keep passage search fast during a capture ([#2976](https://github.com/Artexis10/exomem/issues/2976)) ([a4dd717](https://github.com/Artexis10/exomem/commit/a4dd71772be1cd7b809c0d8f70c1e7fbfb1c03f0))
* **runtime:** background passes give way to requests in flight ([#2970](https://github.com/Artexis10/exomem/issues/2970)) ([25739fc](https://github.com/Artexis10/exomem/commit/25739fc930471659418305db257838215b365dc5))
* **service:** shorten the worker's GIL switch interval to 1 ms ([#2979](https://github.com/Artexis10/exomem/issues/2979)) ([3cc021d](https://github.com/Artexis10/exomem/commit/3cc021dd5b60a4e8cb8e1802299b7a8398751f23))
* **vault-store:** a save enriches and derives only the page it adds ([#2969](https://github.com/Artexis10/exomem/issues/2969)) ([833780f](https://github.com/Artexis10/exomem/commit/833780ff825cefd74f0d981083d5d7786d25a05c))

## [0.193.0](https://github.com/Artexis10/exomem/compare/v0.192.0...v0.193.0) (2026-11-20)


### Features

* **licensing:** offer Exomem Cloud source, add CLA, trademark policy and Apache-2.0 client artifacts ([#2952](https://github.com/Artexis10/exomem/issues/2952)) ([77c5922](https://github.com/Artexis10/exomem/commit/77c5922ac45a5c31d78991509df25b3e285133c2))
* **service:** write a per-thread CPU and stack dump on SIGUSR1 ([#2962](https://github.com/Artexis10/exomem/issues/2962)) ([660be07](https://github.com/Artexis10/exomem/commit/660be07d725cfe06c9a2852802d8eb0b536730fc))


### Bug Fixes

* **media-store:** admit an upload as unknown when the pool marker cannot be read ([#2960](https://github.com/Artexis10/exomem/issues/2960)) ([9c90f0a](https://github.com/Artexis10/exomem/commit/9c90f0a3fed9c24bf0de05473a6b2e661ef6c0c5))
* **originals:** keep suffix-less originals as ordinary files so the census can name them ([#2946](https://github.com/Artexis10/exomem/issues/2946)) ([bc1ee67](https://github.com/Artexis10/exomem/commit/bc1ee6757ff700618d22ef98e9f62e72d80b6430))
* **vault-store:** keep store-mode status and the CLI fence honest once store mode is served ([#2935](https://github.com/Artexis10/exomem/issues/2935)) ([aa46584](https://github.com/Artexis10/exomem/commit/aa465843b9b0c9521d442bc3e7fd890e70acace0))


### Performance

* **cell:** serve passage search faster and index large captured Sources ([#2950](https://github.com/Artexis10/exomem/issues/2950)) ([a08c01c](https://github.com/Artexis10/exomem/commit/a08c01cbd553381d121bfbd4aa7d9a4eab108212))
* **find:** read a store-mode browse as an ordered window that follows its limit ([#2943](https://github.com/Artexis10/exomem/issues/2943)) ([5bffa9f](https://github.com/Artexis10/exomem/commit/5bffa9f90bfa2b29aeaedd2d01eac8f491a90617))
* **store:** decide a store-mode write's pages by scope class instead of one at a time ([#2939](https://github.com/Artexis10/exomem/issues/2939)) ([38b0626](https://github.com/Artexis10/exomem/commit/38b062669cb29231ca82f68af7c915566ce20c4a))

## [0.192.0](https://github.com/Artexis10/exomem/compare/v0.191.0...v0.192.0) (2026-11-20)


### Features

* **recall:** carry the person's recorded positions into maps recall ([#2921](https://github.com/Artexis10/exomem/issues/2921)) ([56a0ff0](https://github.com/Artexis10/exomem/commit/56a0ff0c853bcd0a456bfb4293471eebc378d1be))

## [0.191.0](https://github.com/Artexis10/exomem/compare/v0.190.0...v0.191.0) (2026-11-20)


### Features

* **outcome:** seed several pages and give one arm its own Exomem setting ([#2925](https://github.com/Artexis10/exomem/issues/2925)) ([6044bc5](https://github.com/Artexis10/exomem/commit/6044bc592405307143d1659e986047cea4425307))


### Bug Fixes

* **activation:** finish typed connections: profiles, lazy reasons and raw links ([#2927](https://github.com/Artexis10/exomem/issues/2927)) ([5bd6e07](https://github.com/Artexis10/exomem/commit/5bd6e0775c24f267a278767b2457e52dfe69adc9))
* **media:** publish media results in quiet-gap batches and keep the graph incremental ([#2940](https://github.com/Artexis10/exomem/issues/2940)) ([6d1e151](https://github.com/Artexis10/exomem/commit/6d1e151d54a8d82361855817955e69a0d27ad403))
* **media:** say at boot when enrolled voiceprints cannot be matched ([#2937](https://github.com/Artexis10/exomem/issues/2937)) ([f6fc5f9](https://github.com/Artexis10/exomem/commit/f6fc5f950cff5741681cf1f1cdfc13d7125fe198))
* **vault-store:** close the store writer gaps and make a folder recovery linear ([#2934](https://github.com/Artexis10/exomem/issues/2934)) ([5bf0025](https://github.com/Artexis10/exomem/commit/5bf00257454ec90e15e02437758c5e8d9e4c033b))
* **vault-store:** read stored folders, links and plans from the store, not projected files ([#2892](https://github.com/Artexis10/exomem/issues/2892)) ([0472056](https://github.com/Artexis10/exomem/commit/0472056b146ac7000dad8994cb8b4d8a05dd9837))


### Performance

* **vault-store:** remember ownership per process and warm store-mode scope reads after start ([#2936](https://github.com/Artexis10/exomem/issues/2936)) ([266b3c1](https://github.com/Artexis10/exomem/commit/266b3c196db167aa28052baa9595db77badabaea))

## [0.190.0](https://github.com/Artexis10/exomem/compare/v0.189.0...v0.190.0) (2026-11-19)


### Features

* **activation:** serve the graph's typed connections with reasons in recall ([#2924](https://github.com/Artexis10/exomem/issues/2924)) ([154f6fd](https://github.com/Artexis10/exomem/commit/154f6fdd190b4aefc214984e34a1005b6c22dcec))

## [0.189.0](https://github.com/Artexis10/exomem/compare/v0.188.0...v0.189.0) (2026-11-19)


### Features

* **records:** route captures by declaration and serve a collection's capture method ([#2919](https://github.com/Artexis10/exomem/issues/2919)) ([aff95f5](https://github.com/Artexis10/exomem/commit/aff95f57ca39a7778c2b5eaccd99df3029c8b6ea))
* **sources:** check a document's identity at capture, correct Sources without re-upload, and keep write receipts honest ([#2902](https://github.com/Artexis10/exomem/issues/2902)) ([3f332ca](https://github.com/Artexis10/exomem/commit/3f332ca93180b6b1e8650afd09668c894adc6834))


### Bug Fixes

* **brief:** keep only the second-hop notes nearest the seed ([#2913](https://github.com/Artexis10/exomem/issues/2913)) ([690e55f](https://github.com/Artexis10/exomem/commit/690e55fde7df377af7c8e4a3ed5b362a93b0bd35))
* **sources:** offer the correction call only to a caller who can record it ([#2915](https://github.com/Artexis10/exomem/issues/2915)) ([9ef9da6](https://github.com/Artexis10/exomem/commit/9ef9da6fc9ebe3ffeaa9df51134afa0119accd0b))
* **writer-lease:** stop batch media work from starving foreground writes ([#2917](https://github.com/Artexis10/exomem/issues/2917)) ([e8feb20](https://github.com/Artexis10/exomem/commit/e8feb20f3df85627a75273a81a215bbdd23c371d))

## [0.188.0](https://github.com/Artexis10/exomem/compare/v0.187.0...v0.188.0) (2026-11-17)


### Features

* **ownership:** ask the connected agent whether a page belongs in its project ([#2903](https://github.com/Artexis10/exomem/issues/2903)) ([32e22c0](https://github.com/Artexis10/exomem/commit/32e22c042a64a1250aa91048b133c7b8805fdce8))
* **storage:** keep one copy of identical originals in shared storage ([#2887](https://github.com/Artexis10/exomem/issues/2887)) ([fd2c06f](https://github.com/Artexis10/exomem/commit/fd2c06ff59d8ac807a58d85891a2a6d149fabcfd))

## [0.187.0](https://github.com/Artexis10/exomem/compare/v0.186.0...v0.187.0) (2026-11-17)


### Features

* **curation:** move and rename pages with lineage, governed pointer writes and undo ([#2883](https://github.com/Artexis10/exomem/issues/2883)) ([6e0f2e8](https://github.com/Artexis10/exomem/commit/6e0f2e813707d2f6a65b791acc08d59344af7081))
* **profiles:** serve domain profiles, curate them with the owner, and carry routing tables as vault skills ([#2897](https://github.com/Artexis10/exomem/issues/2897)) ([2c31896](https://github.com/Artexis10/exomem/commit/2c31896222d16887b9e328fa8accee3a7fb29891))
* **sources:** erase a captured Source in file mode ([#2898](https://github.com/Artexis10/exomem/issues/2898)) ([0618f47](https://github.com/Artexis10/exomem/commit/0618f474479168eaec410e72c4a8d3ca15bdc743))


### Bug Fixes

* **reconcile:** ignore trash of files outside the Knowledge Base when proving lifecycle cleanup ([#2896](https://github.com/Artexis10/exomem/issues/2896)) ([26d7d8e](https://github.com/Artexis10/exomem/commit/26d7d8ee2eeb0585e8fa5d8e3b4af25e9a5b0be6))
* **vault-store:** report store-mode state from the store and fence the CLI before the registry path ([#2894](https://github.com/Artexis10/exomem/issues/2894)) ([01cd0fb](https://github.com/Artexis10/exomem/commit/01cd0fbde884af88665b689ba8cc6226c29dd389))

## [0.186.0](https://github.com/Artexis10/exomem/compare/v0.185.0...v0.186.0) (2026-11-17)


### Features

* **naming:** name new notes and entities by their title ([#2890](https://github.com/Artexis10/exomem/issues/2890)) ([ec6bf42](https://github.com/Artexis10/exomem/commit/ec6bf422b23b8531e2a2fabd4ad08bf1778a06c1))
* rank declared passages, inventory captured Sources and bind Source dependencies ([#2852](https://github.com/Artexis10/exomem/issues/2852)) ([4b186f4](https://github.com/Artexis10/exomem/commit/4b186f470f918338eb92fda020e7c4f82ab4ed48))


### Bug Fixes

* **service:** keep a managed worker's idle supervisor connections past the pool expiry ([#2891](https://github.com/Artexis10/exomem/issues/2891)) ([e638179](https://github.com/Artexis10/exomem/commit/e63817968b7bd3bf55102ca9189c4dca983f59e3))
* **upload:** name the send in every file upload reply and the way on after a refused send ([#2893](https://github.com/Artexis10/exomem/issues/2893)) ([c493bd0](https://github.com/Artexis10/exomem/commit/c493bd060916f3b4f89a2289ed94e2bcde06375a))

## [0.185.0](https://github.com/Artexis10/exomem/compare/v0.184.1...v0.185.0) (2026-11-16)


### Features

* **brief:** read the brief of a researched subject through read_page ([#2879](https://github.com/Artexis10/exomem/issues/2879)) ([14385db](https://github.com/Artexis10/exomem/commit/14385db21c077bcc7d35851055b654cefbfd9212))
* **cloud:** size the catalogue build from the rehearsal's measurements ([#2877](https://github.com/Artexis10/exomem/issues/2877)) ([5dc2d08](https://github.com/Artexis10/exomem/commit/5dc2d08a8cf08760e75c581db7c5d3143db0d11b))
* **layout:** report the vault layout in status and doctor without refusing ([#2881](https://github.com/Artexis10/exomem/issues/2881)) ([d4ca590](https://github.com/Artexis10/exomem/commit/d4ca590cc9031b0c61ce2dfcc120c0bc8965f1ee))
* **relayout:** plan the move to the root vault layout without writing ([#2876](https://github.com/Artexis10/exomem/issues/2876)) ([dd9484d](https://github.com/Artexis10/exomem/commit/dd9484dca1bd66af34f36be5da6e8082f63dfe0d))


### Bug Fixes

* **artifacts:** name every unread receipt field and count every saved file ([#2875](https://github.com/Artexis10/exomem/issues/2875)) ([a924b14](https://github.com/Artexis10/exomem/commit/a924b14debc5f3af6fb70141a359fd9eac44324a))
* **auth:** refuse credential writes when the working-directory .env swaps an exported store ([#2880](https://github.com/Artexis10/exomem/issues/2880)) ([1e51740](https://github.com/Artexis10/exomem/commit/1e51740ac302e47fbaa70f1f49db460813a0812e))
* **relayout:** keep sidecar names and plan links to .md.md pages correctly ([#2884](https://github.com/Artexis10/exomem/issues/2884)) ([5112892](https://github.com/Artexis10/exomem/commit/5112892e3ffb736115115f812436a066a78b16ba))
* **vault-store:** list just-saved pages at once in store mode and harden the real-vault rehearsal ([#2882](https://github.com/Artexis10/exomem/issues/2882)) ([cffdb5e](https://github.com/Artexis10/exomem/commit/cffdb5e6b0230741faacf44f407407c7e8372612))

## [0.184.1](https://github.com/Artexis10/exomem/compare/v0.184.0...v0.184.1) (2026-11-16)


### Bug Fixes

* **artifacts:** never report a committed file as failed ([#2872](https://github.com/Artexis10/exomem/issues/2872)) ([730d91e](https://github.com/Artexis10/exomem/commit/730d91e428aa98bd2feba8af4453f35095ea627c))
* **vault-store:** run the store-mode suites on native Windows, fix six Windows defects and add the rehearsal driver ([#2861](https://github.com/Artexis10/exomem/issues/2861)) ([570259a](https://github.com/Artexis10/exomem/commit/570259af2dd6c854e459dcc7732a56a81ccd386a))

## [0.184.0](https://github.com/Artexis10/exomem/compare/v0.183.0...v0.184.0) (2026-11-16)


### Features

* **cloud:** rehearse the catalogue pre-warm and clear a patched upgrade hold ([#2857](https://github.com/Artexis10/exomem/issues/2857)) ([6458f65](https://github.com/Artexis10/exomem/commit/6458f65fd777f956a0632150595276bf07fba50c))
* **context:** send the stance once per conversation until it changes ([#2863](https://github.com/Artexis10/exomem/issues/2863)) ([2947313](https://github.com/Artexis10/exomem/commit/2947313c34347ce82c42b16e2c1ea949354c90b9))
* **upload:** cancel waiting held uploads ([#2854](https://github.com/Artexis10/exomem/issues/2854)) ([0be21e4](https://github.com/Artexis10/exomem/commit/0be21e4a9930c4e438f533fed55faa3a436a8da0))


### Bug Fixes

* **context:** explain a held stance to clients and keep the held-block rule in one place ([#2866](https://github.com/Artexis10/exomem/issues/2866)) ([e3ffb7a](https://github.com/Artexis10/exomem/commit/e3ffb7ad0115885b13a49b6b5c4af7b5e700d787))
* **context:** give the stance its own bound and scope per-subject recall ([#2862](https://github.com/Artexis10/exomem/issues/2862)) ([cd42207](https://github.com/Artexis10/exomem/commit/cd422072eb65f43df26f8a33d4d979f7ecb06fb1))
* **records:** keep import status honest about unknown and unread counts ([#2867](https://github.com/Artexis10/exomem/issues/2867)) ([1737f6b](https://github.com/Artexis10/exomem/commit/1737f6b21153e54fc616ea400099c99b7628dc39))
* **sources:** keep a Source card's pointer to its bytes true, or make the drift visible ([#2851](https://github.com/Artexis10/exomem/issues/2851)) ([9c4151e](https://github.com/Artexis10/exomem/commit/9c4151ecbcbe3f8f6f3d82cba2d0064261639109))


### Performance

* **egress:** walk only the placement layers in the owner's aggregate check ([#2855](https://github.com/Artexis10/exomem/issues/2855)) ([22492a4](https://github.com/Artexis10/exomem/commit/22492a4918651129bac09ea9866fd74ea47661b0))
* **records:** bound import batch steps and answer import status beside the store thread ([#2865](https://github.com/Artexis10/exomem/issues/2865)) ([3b6ebee](https://github.com/Artexis10/exomem/commit/3b6ebee79fdbdb2bcfc56d50013cfbeb6b02b624))
* **records:** select store query rows in SQL under a CPU deadline ([#2859](https://github.com/Artexis10/exomem/issues/2859)) ([cdf68c9](https://github.com/Artexis10/exomem/commit/cdf68c9b3707906cb50decb7bd781a3f21df2052))

## [0.183.0](https://github.com/Artexis10/exomem/compare/v0.182.0...v0.183.0) (2026-11-15)


### Features

* **hook:** deliver changed session context on every native turn ([#2845](https://github.com/Artexis10/exomem/issues/2845)) ([0c58ddb](https://github.com/Artexis10/exomem/commit/0c58ddbf64dad3722df4eb8fae14c3f5b786e097))


### Bug Fixes

* **cellctl:** yield waiting catalogue builds before same-node stops ([#2843](https://github.com/Artexis10/exomem/issues/2843)) ([e25f1d0](https://github.com/Artexis10/exomem/commit/e25f1d010e56047b8aaaf47b25a420b3a9245028))
* **context:** project found leads before their links are read ([#2856](https://github.com/Artexis10/exomem/issues/2856)) ([ea7d237](https://github.com/Artexis10/exomem/commit/ea7d2378c51ef7834340d446789cf892a5c3fd01))
* **mcp:** show a misplaced-argument refusal in the text a host reads ([#2847](https://github.com/Artexis10/exomem/issues/2847)) ([3810d8f](https://github.com/Artexis10/exomem/commit/3810d8fe7af0c5e9ab7ef7b849ca4431c7290927))
* **media:** count the eviction margin in a retained store's shortfall ([#2850](https://github.com/Artexis10/exomem/issues/2850)) ([11db346](https://github.com/Artexis10/exomem/commit/11db3462f51ff553027eb5b2b389cc7ef1187f1d))
* **records:** reject null required values, preview the whole import source, and bind a row id in one read ([#2853](https://github.com/Artexis10/exomem/issues/2853)) ([306d89b](https://github.com/Artexis10/exomem/commit/306d89b063966094264942f9cc7b0ac3389ec849))
* **recovery:** admit a trash recovery as a move for a restricted writer ([#2826](https://github.com/Artexis10/exomem/issues/2826)) ([6958d2a](https://github.com/Artexis10/exomem/commit/6958d2a48b0e52d481f633647246d0d4d3c77f9b))
* **server:** run the shutdown on SIGTERM and let a store-mode rollback project its queue ([#2805](https://github.com/Artexis10/exomem/issues/2805)) ([58dc949](https://github.com/Artexis10/exomem/commit/58dc94907eefe1c71e97621be0a12dd82ea38678))
* **vault-store:** bring a trashed note back in store mode, project only where a process can record, and keep derived rows equal to file mode ([#2818](https://github.com/Artexis10/exomem/issues/2818)) ([7aaa8cd](https://github.com/Artexis10/exomem/commit/7aaa8cd34c8b38a97c6293d862aecd78bf1f162d))


### Performance

* **governance:** keep scope sets across restricted store-mode reads ([#2846](https://github.com/Artexis10/exomem/issues/2846)) ([802e246](https://github.com/Artexis10/exomem/commit/802e2462e7e7f28ef52103925229e5e7caf56c8d))
* **vault-store:** make a store commit a delta of the semantic corpus context ([#2824](https://github.com/Artexis10/exomem/issues/2824)) ([46553c9](https://github.com/Artexis10/exomem/commit/46553c97e01e3b392b91cc7c6f100af7665f8da0))

## [0.182.0](https://github.com/Artexis10/exomem/compare/v0.181.0...v0.182.0) (2026-11-15)


### Features

* **skills:** serve vault skills as session context ([#2841](https://github.com/Artexis10/exomem/issues/2841)) ([8693c80](https://github.com/Artexis10/exomem/commit/8693c8049dd6ecd200d53b7754f6b4678981e7c7))
* **stance:** serve stance on release-gated vaults and let a vault set its budget ([#2837](https://github.com/Artexis10/exomem/issues/2837)) ([fb205fe](https://github.com/Artexis10/exomem/commit/fb205fe4ea44fc1242468be0f034fcd5e4398208))


### Bug Fixes

* **media:** harden the media edge canary and the upgrade schema check ([#2839](https://github.com/Artexis10/exomem/issues/2839)) ([29a5fdc](https://github.com/Artexis10/exomem/commit/29a5fdcd8307b1caeab3b6ed5bc13fd3f8b17e42))


### Performance

* **vault-store:** decide a sweep's pages in one context, and keep review records out of the registry pass ([#2817](https://github.com/Artexis10/exomem/issues/2817)) ([46dffc4](https://github.com/Artexis10/exomem/commit/46dffc4b537ff9f38e67392ff52e6282ddc7bd92))

## [0.181.0](https://github.com/Artexis10/exomem/compare/v0.180.1...v0.181.0) (2026-11-15)


### Features

* **cloud:** prewarm cell catalogues before upgrade stops ([#2819](https://github.com/Artexis10/exomem/issues/2819)) ([3d6eddd](https://github.com/Artexis10/exomem/commit/3d6edddc1490922a88fff8fadc7493c2374e9afa))


### Bug Fixes

* **media:** call B2 API v4 from the media edge ([#2836](https://github.com/Artexis10/exomem/issues/2836)) ([af18fde](https://github.com/Artexis10/exomem/commit/af18fde1e59259eb0f8c3703af9b4fe2b5a23226))
* report work in task-context method spans ([#2835](https://github.com/Artexis10/exomem/issues/2835)) ([8a337d7](https://github.com/Artexis10/exomem/commit/8a337d7c31677a34ab3db29c452b47bd04076ca6))

## [0.180.1](https://github.com/Artexis10/exomem/compare/v0.180.0...v0.180.1) (2026-11-15)


### Bug Fixes

* **readiness:** report idle before the first lexical repair ([#2827](https://github.com/Artexis10/exomem/issues/2827)) ([7a4d4f8](https://github.com/Artexis10/exomem/commit/7a4d4f8edcb5b0e8575dbc9019aaa15ea4a1d663))
* **vault-store:** read stored pages in the maintenance scans and answer validation as the commit does ([#2811](https://github.com/Artexis10/exomem/issues/2811)) ([ca48e57](https://github.com/Artexis10/exomem/commit/ca48e5798e32a66ab8958a0f24de1e748214cf4a))

## [0.180.0](https://github.com/Artexis10/exomem/compare/v0.179.2...v0.180.0) (2026-11-15)


### Features

* **cloud:** shorten the cell upgrade stop and refuse a partial schema ([#2746](https://github.com/Artexis10/exomem/issues/2746)) ([f520521](https://github.com/Artexis10/exomem/commit/f520521da207ed0ec895d65e47e0cbe9ef37db17))


### Bug Fixes

* **cloud:** let cellctl read the media edge signing key ([#2828](https://github.com/Artexis10/exomem/issues/2828)) ([06a181a](https://github.com/Artexis10/exomem/commit/06a181ac53ce9e6ac5dfd8c2271c01e7fba4ca43))
* resolve capture identity from current canonical store ([#2823](https://github.com/Artexis10/exomem/issues/2823)) ([4d81a48](https://github.com/Artexis10/exomem/commit/4d81a48d9d662fc572b98a491cc3acfc3310d813))

## [0.179.2](https://github.com/Artexis10/exomem/compare/v0.179.1...v0.179.2) (2026-11-15)


### Bug Fixes

* **duplicates:** index legacy Evidence originals after upgrade ([#2820](https://github.com/Artexis10/exomem/issues/2820)) ([8249dc1](https://github.com/Artexis10/exomem/commit/8249dc1ca784cf83578d03f8795b317f44a8f456))

## [0.179.1](https://github.com/Artexis10/exomem/compare/v0.179.0...v0.179.1) (2026-11-14)


### Bug Fixes

* **readiness:** reuse bounded probes and retire late results ([#2812](https://github.com/Artexis10/exomem/issues/2812)) ([9812f1b](https://github.com/Artexis10/exomem/commit/9812f1b2d85e55dd6e0aad5c28bb41451581ffee))


### Performance

* **vault-store:** do hub-read work once per path and keep the recall resolver current across a commit ([#2806](https://github.com/Artexis10/exomem/issues/2806)) ([73264fe](https://github.com/Artexis10/exomem/commit/73264fe494fc0fc21378dd6c4362bb2a122e5bb7))

## [0.179.0](https://github.com/Artexis10/exomem/compare/v0.178.0...v0.179.0) (2026-11-14)


### Features

* **vault-store:** read commands answer from the store snapshot ([#2791](https://github.com/Artexis10/exomem/issues/2791)) ([30f6b37](https://github.com/Artexis10/exomem/commit/30f6b379056db00de392bd15d198455f5dd51d84))


### Bug Fixes

* **vault-store:** answer every read from the store and decide restriction from the caller ([#2803](https://github.com/Artexis10/exomem/issues/2803)) ([be6ccf0](https://github.com/Artexis10/exomem/commit/be6ccf0582f16a54e6710879b3c1304cc2de18b4))
* **vault-store:** make lifecycle writes kill-safe and commit background writes when served ([#2802](https://github.com/Artexis10/exomem/issues/2802)) ([180848b](https://github.com/Artexis10/exomem/commit/180848b70c3877b055eec322f04c0f80b2af5d00))


### Performance

* **recall:** remove two per-request costs that leave the reply unchanged ([#2798](https://github.com/Artexis10/exomem/issues/2798)) ([86e5eb1](https://github.com/Artexis10/exomem/commit/86e5eb10bb0fd5b4091c5b3ee0cb0745df519b6f))
* **review:** read review listings and decisions from one held pass ([#2801](https://github.com/Artexis10/exomem/issues/2801)) ([0f74ff2](https://github.com/Artexis10/exomem/commit/0f74ff205934773cad4019a576d7368ef882acdb))
* **review:** sweep only eligible chunks for contradictions, and only the changed pages ([#2799](https://github.com/Artexis10/exomem/issues/2799)) ([9c1c0bf](https://github.com/Artexis10/exomem/commit/9c1c0bfcd74364115643f1636e2311e1260c30a3))

## [0.178.0](https://github.com/Artexis10/exomem/compare/v0.177.1...v0.178.0) (2026-11-13)


### Features

* **vault-store:** decide restricted relation reads from stored page facts ([#2790](https://github.com/Artexis10/exomem/issues/2790)) ([7446e35](https://github.com/Artexis10/exomem/commit/7446e35f75f7cd08c6899d306084e53ea3b65fec))


### Bug Fixes

* **release:** qualify fixed sources while main advances ([#2786](https://github.com/Artexis10/exomem/issues/2786)) ([d50d3bd](https://github.com/Artexis10/exomem/commit/d50d3bd8a0f844a3e845ff2dcaa8b9d9b21a1342))
* **review:** bind a review item id from its stored due entry ([#2795](https://github.com/Artexis10/exomem/issues/2795)) ([4a8a8a5](https://github.com/Artexis10/exomem/commit/4a8a8a517a63e5f7b2111da13991f2b22156823b))

## [0.177.1](https://github.com/Artexis10/exomem/compare/v0.177.0...v0.177.1) (2026-11-13)


### Bug Fixes

* **benchmarks:** preserve statement provenance and calibration gates ([#2787](https://github.com/Artexis10/exomem/issues/2787)) ([3396b59](https://github.com/Artexis10/exomem/commit/3396b5906d1ac786bb5fef407d49f8a5e5a385f3))
* **semantic:** enforce selected kinds and strict governed rows ([#2784](https://github.com/Artexis10/exomem/issues/2784)) ([e6d48b8](https://github.com/Artexis10/exomem/commit/e6d48b8737d8d5225c796caff987fcb2bab410fa))


### Performance

* **graph:** filter relations on a hub without interpreting every linking page ([#2789](https://github.com/Artexis10/exomem/issues/2789)) ([9a976be](https://github.com/Artexis10/exomem/commit/9a976bec7a25d885ca968b0565d503bef784fc1a))

## [0.177.0](https://github.com/Artexis10/exomem/compare/v0.176.0...v0.177.0) (2026-11-13)


### Features

* **vault-store:** answer store-mode graph and link reads from derived inbound tables ([#2753](https://github.com/Artexis10/exomem/issues/2753)) ([64992e5](https://github.com/Artexis10/exomem/commit/64992e5fcee0f604dedbc277564d712405538cfa))


### Bug Fixes

* **readiness:** measure lease proof without owner diagnostics ([#2782](https://github.com/Artexis10/exomem/issues/2782)) ([c79559b](https://github.com/Artexis10/exomem/commit/c79559b83745537aac3709ac475bb3ce2c6ed20a))
* **review:** resolve a review item before taking the vault write boundary ([#2780](https://github.com/Artexis10/exomem/issues/2780)) ([6ce4e18](https://github.com/Artexis10/exomem/commit/6ce4e1853d26830cc127b2ba1e18d006d399ac8d))

## [0.176.0](https://github.com/Artexis10/exomem/compare/v0.175.1...v0.176.0) (2026-11-12)


### Features

* **sensing:** add a disabled pipeline for relation proposals ([#2730](https://github.com/Artexis10/exomem/issues/2730)) ([3cf084b](https://github.com/Artexis10/exomem/commit/3cf084baa4937b6528d71d326d2066eeb810246e))

## [0.175.1](https://github.com/Artexis10/exomem/compare/v0.175.0...v0.175.1) (2026-11-12)


### Bug Fixes

* **bench:** preserve billing and context replay conditions ([#2778](https://github.com/Artexis10/exomem/issues/2778)) ([3211d11](https://github.com/Artexis10/exomem/commit/3211d115653fc2b22a629ac7532503d5a2d22a17))
* **find:** keep a restricted caller's relation filter unchanged by writes it may not see ([#2766](https://github.com/Artexis10/exomem/issues/2766)) ([79b8b35](https://github.com/Artexis10/exomem/commit/79b8b35faa6a34b64620f982202cbf2fadfee604))
* **graph:** reuse resident topology digests across checkpointless reads ([#2775](https://github.com/Artexis10/exomem/issues/2775)) ([c7889bd](https://github.com/Artexis10/exomem/commit/c7889bd57efa1898867f4cbfb6559da9fb0c0fae))

## [0.175.0](https://github.com/Artexis10/exomem/compare/v0.174.0...v0.175.0) (2026-11-12)


### Features

* **cloud:** one-command platform upgrade, and release tags start cell rollout ([#2760](https://github.com/Artexis10/exomem/issues/2760)) ([9eec48b](https://github.com/Artexis10/exomem/commit/9eec48b8cf8437d1cc3a010059afafeafa92268f))
* **vault-store:** tombstone, receipt and publish governed writes around a store-mode commit ([#2742](https://github.com/Artexis10/exomem/issues/2742)) ([33417c0](https://github.com/Artexis10/exomem/commit/33417c0f872d69a40685263784c5f18d97fe3a98))


### Bug Fixes

* **cloud:** pin shipped skill install lines to the release they ship ([#2768](https://github.com/Artexis10/exomem/issues/2768)) ([cc22bd3](https://github.com/Artexis10/exomem/commit/cc22bd33bfdbb50ff4b4ca49c99ec6d648d81205))
* **find:** corroborate BM25-only candidates by word majority, not lane absence ([#2762](https://github.com/Artexis10/exomem/issues/2762)) ([3e6d41e](https://github.com/Artexis10/exomem/commit/3e6d41eb835397053f820d62758cfda31ba2a5eb))
* **records:** report unreflected observations under a partial claims census ([#2769](https://github.com/Artexis10/exomem/issues/2769)) ([f447ce9](https://github.com/Artexis10/exomem/commit/f447ce9b995a6955a8a223f7e2efd76a85355d47))
* restore Windows import durability and bound warm sweep CPU ([#2773](https://github.com/Artexis10/exomem/issues/2773)) ([6597852](https://github.com/Artexis10/exomem/commit/659785217869b07aec92ec82bd227da9a2f75a04))

## [0.174.0](https://github.com/Artexis10/exomem/compare/v0.173.0...v0.174.0) (2026-11-11)


### Features

* **hooks:** let the agent judge short follow-up turns in MCP mode ([#2733](https://github.com/Artexis10/exomem/issues/2733)) ([c5ef04a](https://github.com/Artexis10/exomem/commit/c5ef04a7a998fce5a71da78537692721778eda31))


### Bug Fixes

* **cloud:** fsync the written files, never the host's os.sync ([#2754](https://github.com/Artexis10/exomem/issues/2754)) ([9019564](https://github.com/Artexis10/exomem/commit/901956425f7a0525d60ce80328a86927959246da))
* **hooks:** ask for recall before a task in the user's own repository ([#2729](https://github.com/Artexis10/exomem/issues/2729)) ([7f30eb9](https://github.com/Artexis10/exomem/commit/7f30eb9e5eda3ae946c45f07922d2f75c4291582))
* **search:** stop treating relative time words as a request for recent notes ([#2740](https://github.com/Artexis10/exomem/issues/2740)) ([3b0701b](https://github.com/Artexis10/exomem/commit/3b0701b0ba9049bc622ffcf61d424c13fd06d974))

## [0.173.0](https://github.com/Artexis10/exomem/compare/v0.172.0...v0.173.0) (2026-11-11)


### Features

* **vault-store:** answer store-mode readers with SQL over the store ([#2727](https://github.com/Artexis10/exomem/issues/2727)) ([8ce4cd1](https://github.com/Artexis10/exomem/commit/8ce4cd172f0d79b2d5bcb82e2bd69915ed5a455e))


### Bug Fixes

* **dimensions:** keep a restricted caller's edge read unchanged by writes it may not see ([#2736](https://github.com/Artexis10/exomem/issues/2736)) ([1d4e971](https://github.com/Artexis10/exomem/commit/1d4e971ce775c2126c0c351a5ccd38d323731307))
* **search:** match dataset values by their distinctive words ([#2745](https://github.com/Artexis10/exomem/issues/2745)) ([9fddcc6](https://github.com/Artexis10/exomem/commit/9fddcc6e26e594486b4ae1f1fff97d001f9f257d))

## [0.172.0](https://github.com/Artexis10/exomem/compare/v0.171.0...v0.172.0) (2026-11-11)


### Features

* **benchmarks:** build slice 1 of the synthetic epistemic world ([#2739](https://github.com/Artexis10/exomem/issues/2739)) ([7bb4647](https://github.com/Artexis10/exomem/commit/7bb4647598985b47810896412b2dc92b470f3712))
* **vault-store:** move, trash and recover binaries, folders and scene frames in store mode ([#2728](https://github.com/Artexis10/exomem/issues/2728)) ([2eace67](https://github.com/Artexis10/exomem/commit/2eace673681968858f93a8f2e4443c38179be8f5))


### Bug Fixes

* **service:** let the target release report whether it can serve the state ([#2748](https://github.com/Artexis10/exomem/issues/2748)) ([8e0249d](https://github.com/Artexis10/exomem/commit/8e0249dba014666f2c185ad1ebd4e1fd9f7cab9c))


### Performance

* **governance:** decide each page's container parents once per request in a content filter ([#2737](https://github.com/Artexis10/exomem/issues/2737)) ([a7703dd](https://github.com/Artexis10/exomem/commit/a7703dd798da6b344c9a66f91889a432cdb3a5f1))

## [0.171.0](https://github.com/Artexis10/exomem/compare/v0.170.0...v0.171.0) (2026-11-11)


### Features

* **cloud:** purge a deleted cell's backups and media automatically ([#2658](https://github.com/Artexis10/exomem/issues/2658)) ([3ee42d3](https://github.com/Artexis10/exomem/commit/3ee42d31bbe3b96fbde108bbb8803b52cf0ff46e))
* **cloud:** set each release's cell image with the cloud-deploy workflow ([#2724](https://github.com/Artexis10/exomem/issues/2724)) ([fe04fce](https://github.com/Artexis10/exomem/commit/fe04fcec5021c0f72f9bc83e41522d3ae36046e0))
* **cloud:** upgrade windows, pinned attempts and rollout alerts for cells ([#2722](https://github.com/Artexis10/exomem/issues/2722)) ([36e51f3](https://github.com/Artexis10/exomem/commit/36e51f351b2f00d541db496ccc47adda5eb7d47b))
* **collections:** list the rows that refer to each row through an inverse reference index ([#2695](https://github.com/Artexis10/exomem/issues/2695)) ([9688e74](https://github.com/Artexis10/exomem/commit/9688e74789f7449178eeed6eabe13a6441d3bb50))
* **import:** import a folder by sending one archive over MCP ([#2710](https://github.com/Artexis10/exomem/issues/2710)) ([bf2220f](https://github.com/Artexis10/exomem/commit/bf2220f3a971a70dac198448b68cf6ee5f9e2887))
* **language:** add belief units and the governed asserter, modality, event, quantity and inference keys ([#2642](https://github.com/Artexis10/exomem/issues/2642)) ([9937077](https://github.com/Artexis10/exomem/commit/99370776ae0880bcfc3e6196b0750f530ba9b584))
* **language:** add epistemic dimensions as registry data, with a unit filter and report counts ([#2693](https://github.com/Artexis10/exomem/issues/2693)) ([cbc1238](https://github.com/Artexis10/exomem/commit/cbc12386e0efe86ae6c2bcdc3d22316875411ce2))
* **language:** label kinds in any language and teach the language from the pack ([#2692](https://github.com/Artexis10/exomem/issues/2692)) ([f761f85](https://github.com/Artexis10/exomem/commit/f761f85903bfb37e82c4ffcffba72cf7e16b4314))
* **language:** show a dimension's view in unit search and the context pack ([#2708](https://github.com/Artexis10/exomem/issues/2708)) ([3d33fab](https://github.com/Artexis10/exomem/commit/3d33fabd22416085b2f9eb31f038ade3fc8a5fbe))
* **originals:** verify stored originals in the background and restore from a matching copy ([#2659](https://github.com/Artexis10/exomem/issues/2659)) ([d893dc6](https://github.com/Artexis10/exomem/commit/d893dc6460fd21f7f4515e17a5baf72806df68d5))
* **query:** answer one question across collections through declared references ([#2669](https://github.com/Artexis10/exomem/issues/2669)) ([fb5c2f8](https://github.com/Artexis10/exomem/commit/fb5c2f89a8f18b615d97761efca9d6c670768111))
* **read:** agents read and write body links as [[Title]] ([#2704](https://github.com/Artexis10/exomem/issues/2704)) ([54bf066](https://github.com/Artexis10/exomem/commit/54bf06623d8c634e7f376f6f4034573f7516ff14))
* **search:** find values held only in a small preserved dataset ([#2678](https://github.com/Artexis10/exomem/issues/2678)) ([d671439](https://github.com/Artexis10/exomem/commit/d6714393af0745a2629876e9d1bb4235053cf9d3))
* **spans:** count how often a span's thread waited, to tell GIL contention from one lock wait ([#2711](https://github.com/Artexis10/exomem/issues/2711)) ([96c5415](https://github.com/Artexis10/exomem/commit/96c5415b65bb4e43fbd9e6387f029688839391bf))
* **tools:** name pages by title or short id in MCP calls and replies ([#2621](https://github.com/Artexis10/exomem/issues/2621)) ([b0015df](https://github.com/Artexis10/exomem/commit/b0015df34380b36bbf3b66cff2dd71582d619e9b))
* **tools:** replace the agent tool surface with 23 typed tools and two doors ([#2677](https://github.com/Artexis10/exomem/issues/2677)) ([820b1c0](https://github.com/Artexis10/exomem/commit/820b1c0a6139dc64abbbd1766bdcc7fc9b9fd108))
* **vault-store:** answer recall and governance reads from the store in store mode ([#2682](https://github.com/Artexis10/exomem/issues/2682)) ([ed02d62](https://github.com/Artexis10/exomem/commit/ed02d622db0979231606a3f6123bf927790bf2b4))
* **vault-store:** derive media rows on the store thread and read media-store evictions as no outside change ([#2690](https://github.com/Artexis10/exomem/issues/2690)) ([3655faf](https://github.com/Artexis10/exomem/commit/3655faf3ca577bc4424047396765bd9dc03b4c74))
* **vault-store:** import outside edits to a store-mode vault's files ([#2647](https://github.com/Artexis10/exomem/issues/2647)) ([d6e56a6](https://github.com/Artexis10/exomem/commit/d6e56a6dd74ebaae00805a73f5c3306acad6dcb3))
* **vault-store:** move, recover and trash stored pages in one store transaction ([#2718](https://github.com/Artexis10/exomem/issues/2718)) ([3260ab6](https://github.com/Artexis10/exomem/commit/3260ab6dfde1d9a30d4fff3f77ad3a6f814357ed))
* **vault-store:** order store-mode decisions and let the owner release a refused root ([#2686](https://github.com/Artexis10/exomem/issues/2686)) ([fa86069](https://github.com/Artexis10/exomem/commit/fa86069ec3d994ad2c96ee24709c7f5845904d81))
* **vault-store:** read page bytes and registries from the store in store mode ([#2612](https://github.com/Artexis10/exomem/issues/2612)) ([357f63a](https://github.com/Artexis10/exomem/commit/357f63a0085d40ff8bb3dbca34e572740d606959))
* **vault-store:** route deletes through the store and refuse the other bypass writers by name ([#2633](https://github.com/Artexis10/exomem/issues/2633)) ([cd32323](https://github.com/Artexis10/exomem/commit/cd32323195add8113f10334b855141cd3864bf4f))
* **vault-store:** settle registry state in the background and mark a store-mode vault beside the vault ([#2648](https://github.com/Artexis10/exomem/issues/2648)) ([1479d04](https://github.com/Artexis10/exomem/commit/1479d04f0b4750d4a909b00c15a5e87f0975f4ba))


### Bug Fixes

* **activation:** give an activation no nearer deadline until the operator sets one ([#2685](https://github.com/Artexis10/exomem/issues/2685)) ([c4164f0](https://github.com/Artexis10/exomem/commit/c4164f0ac46d95cd4e5a5beb9e20ea74c45b0a0b))
* **activation:** give each activation its own deadline and serve what it found when it arrives ([#2681](https://github.com/Artexis10/exomem/issues/2681)) ([0672eb4](https://github.com/Artexis10/exomem/commit/0672eb44de5165b09c4efec2c4abd237d6da2af2))
* **activation:** leave task discovery its reserve inside the turn slice's deadline ([#2688](https://github.com/Artexis10/exomem/issues/2688)) ([7e67de8](https://github.com/Artexis10/exomem/commit/7e67de83ab7cc1a3cd0c300946e578bc4e4cbeda))
* **adoption:** confirm a planned duplicate without the duplicate index ([#2649](https://github.com/Artexis10/exomem/issues/2649)) ([4a98900](https://github.com/Artexis10/exomem/commit/4a98900f2e99c565741876d30d9325a9e8814ead))
* **bench:** move the MCP read latency gate and recall canary cases to the new tool surface ([#2705](https://github.com/Artexis10/exomem/issues/2705)) ([d132b2d](https://github.com/Artexis10/exomem/commit/d132b2d64fe4346678f18286c79f6e382b39a540))
* **bench:** wait until a search is served before timing MCP reads ([#2702](https://github.com/Artexis10/exomem/issues/2702)) ([8566d52](https://github.com/Artexis10/exomem/commit/8566d521c5aabe719d5aaed84191d1765b875a7f))
* **census:** stop refusing note writes while a held-filesystem probe runs ([#2654](https://github.com/Artexis10/exomem/issues/2654)) ([845aa3e](https://github.com/Artexis10/exomem/commit/845aa3e0211031399769e776adf9e06fc1d3b0eb))
* **curation:** run each resume step instead of replaying the previous reply ([#2699](https://github.com/Artexis10/exomem/issues/2699)) ([87bb9e2](https://github.com/Artexis10/exomem/commit/87bb9e205ef42c1c1b5629190338cc5deb378566))
* **episodes:** record and revise recaps in activated vaults ([#2713](https://github.com/Artexis10/exomem/issues/2713)) ([e814114](https://github.com/Artexis10/exomem/commit/e8141145b28efef1da1fa2d5f968596e12d2c075))
* **export:** name the cause when a part upload is refused ([#2668](https://github.com/Artexis10/exomem/issues/2668)) ([e6cd5b5](https://github.com/Artexis10/exomem/commit/e6cd5b58c238cdfb3c53143b852c4887bd242a38))
* **find:** stop the relations filter from revealing pages withheld from the caller ([#2703](https://github.com/Artexis10/exomem/issues/2703)) ([87761bf](https://github.com/Artexis10/exomem/commit/87761bff1a2162161362b9dc1e81e1b0580f734f))
* **governance:** resolve a page title under the declared purpose ([#2716](https://github.com/Artexis10/exomem/issues/2716)) ([6ec2811](https://github.com/Artexis10/exomem/commit/6ec28115b47e6cef7dbe0246454d9847d6b1aef1))
* **graph:** stop rebuilding a current graph for Records view rewrites, and cut rebuild writes ([#2676](https://github.com/Artexis10/exomem/issues/2676)) ([53375b1](https://github.com/Artexis10/exomem/commit/53375b1362ea0f8b7f7b935999048cb8fbb78e75))
* **guidance:** correct a note when the user says its advice failed, and recall before advice ([#2641](https://github.com/Artexis10/exomem/issues/2641)) ([c560464](https://github.com/Artexis10/exomem/commit/c560464f2a6ac0b3c3006d224f6855ddb2a5cb94))
* **import:** log one line, not a traceback, while the store refuses an import ([#2723](https://github.com/Artexis10/exomem/issues/2723)) ([a38b61b](https://github.com/Artexis10/exomem/commit/a38b61bcc31bca4e2888139e17719df24cdf4d8a))
* **import:** pause an import batch when the writer coordinator is briefly unreachable ([#2687](https://github.com/Artexis10/exomem/issues/2687)) ([3505b11](https://github.com/Artexis10/exomem/commit/3505b11374e4743fbbd0f3eff3aeb5738d9f10db))
* **import:** refuse in preview what start refuses, and let running jobs take turns ([#2646](https://github.com/Artexis10/exomem/issues/2646)) ([4487cce](https://github.com/Artexis10/exomem/commit/4487cce37743633febf1033d6e18a024e0e7aa94))
* **imports:** lead import status with its message and restart the session backoff once the store answers ([#2680](https://github.com/Artexis10/exomem/issues/2680)) ([e4102bd](https://github.com/Artexis10/exomem/commit/e4102bd2109403f9fe47298c0a7cea1afad7d0d3))
* **imports:** run an import job under its login, not one access token ([#2672](https://github.com/Artexis10/exomem/issues/2672)) ([be5b1be](https://github.com/Artexis10/exomem/commit/be5b1bec96ca616b487945889097cfc5a1ba2616))
* **logging:** reopen the server log when another process rotates it ([#2663](https://github.com/Artexis10/exomem/issues/2663)) ([310f0cb](https://github.com/Artexis10/exomem/commit/310f0cb92e466b647b34beb85bde38b763e14922))
* **media:** check export leftovers and report files changed in a landed window ([#2657](https://github.com/Artexis10/exomem/issues/2657)) ([83d6987](https://github.com/Artexis10/exomem/commit/83d6987d4e304d042aa6899f7bf7651298db9f77))
* **media:** decode a JPEG saved under a raw extension instead of failing it ([#2662](https://github.com/Artexis10/exomem/issues/2662)) ([1145d9e](https://github.com/Artexis10/exomem/commit/1145d9e75a9e3500f35aaa37dc28ca07ad4cfc0d))
* **media:** requeue a job parked for a missing module only once that module can be found ([#2660](https://github.com/Artexis10/exomem/issues/2660)) ([2a613e9](https://github.com/Artexis10/exomem/commit/2a613e92d1f157da28c76c19f515711d0b37811d))
* **outcome:** run eval actors on API credits and record the billing source ([#2726](https://github.com/Artexis10/exomem/issues/2726)) ([339841e](https://github.com/Artexis10/exomem/commit/339841ef55dcacffd690886074459971c71fdfd0))
* **pack:** decide the pack neighbourhood under the declared purpose ([#2712](https://github.com/Artexis10/exomem/issues/2712)) ([61193b9](https://github.com/Artexis10/exomem/commit/61193b929bc306a4796a8efcddaf3c27ac9fda8c))
* **server:** freeze the startup heap before serving ([#2667](https://github.com/Artexis10/exomem/issues/2667)) ([44773d9](https://github.com/Artexis10/exomem/commit/44773d91126a8432dcad5b0a94221a0007938f35))
* **vocabulary:** accept Source captures and their originals in activated vaults ([#2706](https://github.com/Artexis10/exomem/issues/2706)) ([b535db1](https://github.com/Artexis10/exomem/commit/b535db1a09aaa6eafcc3be64d678a89c02f06bb2))
* **vocabulary:** harden the activated vocabulary gate ([#2715](https://github.com/Artexis10/exomem/issues/2715)) ([4f492af](https://github.com/Artexis10/exomem/commit/4f492afffe19365f135f4b3416f8ae3f9ead8c71))


### Performance

* **cli:** keep FastMCP, MCP and the auth-session store out of CLI start-up ([#2719](https://github.com/Artexis10/exomem/issues/2719)) ([bab5b46](https://github.com/Artexis10/exomem/commit/bab5b468c807514c01e2a64d8727de73da445020))
* **due-state:** route a write's terms with one store request for the collections ([#2643](https://github.com/Artexis10/exomem/issues/2643)) ([ec831f7](https://github.com/Artexis10/exomem/commit/ec831f72530729239f1dd8e74bfa20c3026c70d9))
* **lexstore:** check the request budget every 10,000 SQLite instructions, not every 1,000 ([#2714](https://github.com/Artexis10/exomem/issues/2714)) ([2dded22](https://github.com/Artexis10/exomem/commit/2dded225ada036b78197b46172df813cb510346f))

## [0.170.0](https://github.com/Artexis10/exomem/compare/v0.169.0...v0.170.0) (2026-11-09)


### Features

* **import:** file a staged folder with one repeatable call ([#2554](https://github.com/Artexis10/exomem/issues/2554)) ([dbf5dd9](https://github.com/Artexis10/exomem/commit/dbf5dd9f0aecadfd8ee65b8dce117046ba47b19c))
* store identical content once and fold existing duplicates ([#2631](https://github.com/Artexis10/exomem/issues/2631)) ([add9ee2](https://github.com/Artexis10/exomem/commit/add9ee227e1e5d6d449a128603563d71670729a0))
* **vault-store:** list held items and resolve them by keeping the person's file or the store's page ([#2616](https://github.com/Artexis10/exomem/issues/2616)) ([ff46bf4](https://github.com/Artexis10/exomem/commit/ff46bf443126416ea73ff47cba2b6a5d45248e1b))


### Bug Fixes

* **demo:** wait for the find step's lexical repair before removing the temp copy ([#2640](https://github.com/Artexis10/exomem/issues/2640)) ([5bd0a6c](https://github.com/Artexis10/exomem/commit/5bd0a6ca932213d676af1e1274e6e3beb682a92d))
* **upload:** refuse a large Source ticket upload before its body ([#2645](https://github.com/Artexis10/exomem/issues/2645)) ([7be4edb](https://github.com/Artexis10/exomem/commit/7be4edbfd9f62948397ceed07b9fa248ca172d61))

## [0.169.0](https://github.com/Artexis10/exomem/compare/v0.168.0...v0.169.0) (2026-11-09)


### Features

* **artifacts:** preserve a held zip upload as content-addressed members ([#2624](https://github.com/Artexis10/exomem/issues/2624)) ([be3b280](https://github.com/Artexis10/exomem/commit/be3b280f8a573d250c051f51fc436702b357c4e6))
* **language:** move unit kinds and verdicts into the vocabulary pack, read kind traits ([#2601](https://github.com/Artexis10/exomem/issues/2601)) ([0ac616b](https://github.com/Artexis10/exomem/commit/0ac616bc67cc154cd571b3e05182695503b0f376))
* **media:** decode camera raw originals for viewing and visual search ([#2615](https://github.com/Artexis10/exomem/issues/2615)) ([0af2637](https://github.com/Artexis10/exomem/commit/0af263784c55244fee83d4057aa1ccf9a8e51ee0))
* **media:** let the caller and settings choose the video frame size ([#2608](https://github.com/Artexis10/exomem/issues/2608)) ([41e6c9a](https://github.com/Artexis10/exomem/commit/41e6c9a7c3faab57ccd580193b52d0151d4ce88d))
* **mutation:** yield the write boundary to interactive writes ([#2603](https://github.com/Artexis10/exomem/issues/2603)) ([b666206](https://github.com/Artexis10/exomem/commit/b666206d18ccb9c7f99b5ecf453dae1b6a397747))
* **release:** land an intended release once its checks pass ([#2627](https://github.com/Artexis10/exomem/issues/2627)) ([fd0c454](https://github.com/Artexis10/exomem/commit/fd0c454094e5af228297ce978c15af658a3f75c7))
* **replies:** lead agent replies with the summary and carry only what the next call needs ([#2600](https://github.com/Artexis10/exomem/issues/2600)) ([e635825](https://github.com/Artexis10/exomem/commit/e6358252efced53f10c328ac086ce4da471394c2))
* **vault-store:** commit governed writes in one store transaction ([#2607](https://github.com/Artexis10/exomem/issues/2607)) ([f69b1fb](https://github.com/Artexis10/exomem/commit/f69b1fbef1dfcac1dd0846d712794e8cc1bd9553))
* **vault-store:** embed store pages after commit and leave stale vectors out of search ([#2632](https://github.com/Artexis10/exomem/issues/2632)) ([ec48980](https://github.com/Artexis10/exomem/commit/ec489803ae938bd206add44679be2be992201aef))
* **vault-store:** project store pages to disk and hold a person's edits ([#2583](https://github.com/Artexis10/exomem/issues/2583)) ([0ed7f89](https://github.com/Artexis10/exomem/commit/0ed7f89f5915fc34ca08f57a6f95f43e5f86ce5e))


### Bug Fixes

* **backoff:** share one capped doubling across the persistent retry loops ([#2629](https://github.com/Artexis10/exomem/issues/2629)) ([bf7a91a](https://github.com/Artexis10/exomem/commit/bf7a91a14ba0e8b36d2d28d7dadb2258157ca959))
* **bench:** treat a vanished killed server as stopped in orphan cleanup ([#2606](https://github.com/Artexis10/exomem/issues/2606)) ([1daebc2](https://github.com/Artexis10/exomem/commit/1daebc2838c867d9895768c83cddeeb7cdbf0c76))
* **collections:** carry a stale saved view through a summary conversion as a warning ([#2634](https://github.com/Artexis10/exomem/issues/2634)) ([3e3d20e](https://github.com/Artexis10/exomem/commit/3e3d20ee3833b4b9a0e22046960a5c38ac0d8a4b))
* **context:** report a task lead or method cut for room as budget, not lane_truncated ([#2614](https://github.com/Artexis10/exomem/issues/2614)) ([4a729a7](https://github.com/Artexis10/exomem/commit/4a729a75b05514594be684baf1e68d7ad2830d2f))
* **derived:** cap the retry backoff exponent so a long-failing batch still backs off ([#2625](https://github.com/Artexis10/exomem/issues/2625)) ([7b81e48](https://github.com/Artexis10/exomem/commit/7b81e4899156c741e8a1f5fef42798028d937f67))
* **indexes:** settle the episode compile flake and stop false upsert-incomplete reports ([#2623](https://github.com/Artexis10/exomem/issues/2623)) ([11fd8a8](https://github.com/Artexis10/exomem/commit/11fd8a8bd5d0478f8533076e66d667c53fabe524))
* **media:** close the buildable media store tasks ([#2622](https://github.com/Artexis10/exomem/issues/2622)) ([9ddc213](https://github.com/Artexis10/exomem/commit/9ddc213b4d42804035feb70b8340786e3a3c658a))
* **receipts:** retire the receipt of a write whose rollback restored every path ([#2628](https://github.com/Artexis10/exomem/issues/2628)) ([18503d5](https://github.com/Artexis10/exomem/commit/18503d56392b40d38e46a954d3e79c3c241155c1))


### Performance

* **collections:** batch retired-link reads and explain connector-limited owner writes ([#2605](https://github.com/Artexis10/exomem/issues/2605)) ([0386bec](https://github.com/Artexis10/exomem/commit/0386becf0f5094228f15f037e98eca0cd4f3e202))
* **due-state:** decide the memo's store pages in one store request ([#2630](https://github.com/Artexis10/exomem/issues/2630)) ([4e67905](https://github.com/Artexis10/exomem/commit/4e679056191fec34f1dfa21b7120491ddf83df81))
* **warmup:** build the method-unit statistics in the cold-start warm too ([#2626](https://github.com/Artexis10/exomem/issues/2626)) ([0c2e4d1](https://github.com/Artexis10/exomem/commit/0c2e4d1ee794d5fe72380510929907750ceb1fb1))

## [0.168.0](https://github.com/Artexis10/exomem/compare/v0.167.0...v0.168.0) (2026-11-09)


### Features

* **approvals:** let the owner approve procedures that agents may follow ([#2579](https://github.com/Artexis10/exomem/issues/2579)) ([d980000](https://github.com/Artexis10/exomem/commit/d9800009ef9ef7799729d57b545e11445d47e8bc))
* **cloud:** export a cell in a short pause, a pack and an upload ([#2577](https://github.com/Artexis10/exomem/issues/2577)) ([02d9430](https://github.com/Artexis10/exomem/commit/02d943047c30025eda92dfc5e0ffc403e3c9c9e2))
* **context:** show each task lead's links in the hook and record which links were offered ([#2593](https://github.com/Artexis10/exomem/issues/2593)) ([58c2867](https://github.com/Artexis10/exomem/commit/58c2867be5ebfae44fc0eb0b5ae1b1de5da249fa))
* **relations:** read relation behaviours from the registry instead of keys and families ([#2594](https://github.com/Artexis10/exomem/issues/2594)) ([b75b3a4](https://github.com/Artexis10/exomem/commit/b75b3a4210ebac59f236713ef2bec03d146dcb90))


### Bug Fixes

* **collections:** shorten the cutover stop window and repair what a converted vault reads ([#2598](https://github.com/Artexis10/exomem/issues/2598)) ([91789a9](https://github.com/Artexis10/exomem/commit/91789a98db262551d869927b9ef402908d22ea6c))
* **indexes:** skip write temporaries when counting Sources and Notes ([#2590](https://github.com/Artexis10/exomem/issues/2590)) ([0d6260f](https://github.com/Artexis10/exomem/commit/0d6260fdf9a622b5876c17bb1cbb2482b9b9e16c))
* **recall:** stop the task method search in time to serve the leads already found ([#2589](https://github.com/Artexis10/exomem/issues/2589)) ([15e17b4](https://github.com/Artexis10/exomem/commit/15e17b46b64d2ba26b37384cfc10939b88efaa9f))


### Performance

* **lexstore:** keep the parents a stopped method-unit statistics build interpreted ([#2597](https://github.com/Artexis10/exomem/issues/2597)) ([399c086](https://github.com/Artexis10/exomem/commit/399c0864a67ad48e03ad9679a3b7f0710aa6c110))
* **promotions:** resolve proof links through the shared writer index ([#2591](https://github.com/Artexis10/exomem/issues/2591)) ([52ac01b](https://github.com/Artexis10/exomem/commit/52ac01b8699b58b43691fd50856b8d4f454f29a0))
* **standby:** warm the method-unit statistics before promotion ([#2592](https://github.com/Artexis10/exomem/issues/2592)) ([ff39495](https://github.com/Artexis10/exomem/commit/ff394952bf6012096ccfe489db2572a54e2ee8e5))

## [0.167.0](https://github.com/Artexis10/exomem/compare/v0.166.0...v0.167.0) (2026-11-08)


### Features

* **relations:** refuse generic relations on new edges and offer a ranked choice ([#2582](https://github.com/Artexis10/exomem/issues/2582)) ([fad91f7](https://github.com/Artexis10/exomem/commit/fad91f719069d1dccfb898a98ac87733cb3b1665))
* **vault-store:** add the store-mode read and write contract ([#2569](https://github.com/Artexis10/exomem/issues/2569)) ([f89b165](https://github.com/Artexis10/exomem/commit/f89b165aa857d4e8dee7765cf3a18ac7897e8e50))


### Bug Fixes

* **capture:** name the fix in adoption key refusals and the page of an identical Source hand-over ([#2574](https://github.com/Artexis10/exomem/issues/2574)) ([659c484](https://github.com/Artexis10/exomem/commit/659c484aa27165e1879242fce32452b1d5fae877))
* **derived:** converge only the pages a batch still owns ([#2580](https://github.com/Artexis10/exomem/issues/2580)) ([e419b1b](https://github.com/Artexis10/exomem/commit/e419b1bd5e61bb530327c226d642c2e7bfbd11b9))
* **mode:** show when an idle CPU cache is released ([#2575](https://github.com/Artexis10/exomem/issues/2575)) ([5ea59e8](https://github.com/Artexis10/exomem/commit/5ea59e86f3e993a173ea4244ed9628c181f013c4))


### Performance

* **promotions:** build the link index once when proving open edge notices ([#2581](https://github.com/Artexis10/exomem/issues/2581)) ([020d66b](https://github.com/Artexis10/exomem/commit/020d66bde142c856d0300a3cfed8871095a2e721))
* **recall:** keep one statistics base per admitted page set ([#2576](https://github.com/Artexis10/exomem/issues/2576)) ([9e9f41c](https://github.com/Artexis10/exomem/commit/9e9f41c03fabcd510d112f9f01a9ee82e037b1fe))

## [0.166.0](https://github.com/Artexis10/exomem/compare/v0.165.0...v0.166.0) (2026-11-08)


### Features

* **cloud:** collect released media versions through backup manifests ([#2556](https://github.com/Artexis10/exomem/issues/2556)) ([5c181d5](https://github.com/Artexis10/exomem/commit/5c181d5f7f990d2d636999d619a41060949d17eb))
* **collections:** move structured collections to SQLite-only storage ([#2545](https://github.com/Artexis10/exomem/issues/2545)) ([4f81f0b](https://github.com/Artexis10/exomem/commit/4f81f0bcadcd2901d26ff19c3b64ab462a21954c))
* **vault-store:** add store-mode migrate, verify and rollback behind the off release gate ([#2551](https://github.com/Artexis10/exomem/issues/2551)) ([eabd8df](https://github.com/Artexis10/exomem/commit/eabd8dffecd574cb1512e65ccfe48f204cdbc375))


### Bug Fixes

* **capture:** keep the save when advisory link acceptance names a match ([#2553](https://github.com/Artexis10/exomem/issues/2553)) ([033c693](https://github.com/Artexis10/exomem/commit/033c693d115e7ed75c078ff60a856fe468d6f918))
* **cloud:** route /favicon.ico on the Cloud host to the gateway ([#2561](https://github.com/Artexis10/exomem/issues/2561)) ([0c72b37](https://github.com/Artexis10/exomem/commit/0c72b37d1a03d7caf46986749e9712c5ce8b85e0))
* **recall:** run the dense task lane while the keyword index lags ([#2566](https://github.com/Artexis10/exomem/issues/2566)) ([06cd48b](https://github.com/Artexis10/exomem/commit/06cd48b692eaf9f2c0a7c0d5ed12a226e977bc5f))
* **relations:** keep a reviewed-none decision across edits ([#2548](https://github.com/Artexis10/exomem/issues/2548)) ([02fa0b2](https://github.com/Artexis10/exomem/commit/02fa0b2b72f065b1c05f61779252dd9b516cbbe4))
* spell dismissal calls for the live schema and keep breadth tags in one place ([#2550](https://github.com/Artexis10/exomem/issues/2550)) ([40998f8](https://github.com/Artexis10/exomem/commit/40998f830079f0a954e4dd3ec90119d6684b1945))
* **state:** admit the collection store on a vault with an armed connector boundary ([#2562](https://github.com/Artexis10/exomem/issues/2562)) ([ea55be2](https://github.com/Artexis10/exomem/commit/ea55be25142f7c1addce80748ce1fd257e8538d5))


### Performance

* **resources:** keep recall caches in normal mode until memory runs short ([#2565](https://github.com/Artexis10/exomem/issues/2565)) ([75abd1c](https://github.com/Artexis10/exomem/commit/75abd1c2d4467c27eec78b7a40e7f93574dc49c6))

## [0.165.0](https://github.com/Artexis10/exomem/compare/v0.164.1...v0.165.0) (2026-11-08)


### Features

* **capture:** keep every generated file the agent hands the user ([#2537](https://github.com/Artexis10/exomem/issues/2537)) ([ef5a6a9](https://github.com/Artexis10/exomem/commit/ef5a6a9343610d9703d660c86acbde85d0f5cdc7))
* **cloud:** fit media cleanup to list-only key custody and propose collection of released media ([#2507](https://github.com/Artexis10/exomem/issues/2507)) ([29445f9](https://github.com/Artexis10/exomem/commit/29445f9e47fff942f1937168aabd518a6f7c1dd6))
* **context:** find paraphrased and misspelled pages in task discovery ([#2544](https://github.com/Artexis10/exomem/issues/2544)) ([9fe39c1](https://github.com/Artexis10/exomem/commit/9fe39c1ae6ec7325a0eb0fce52ef07763d2d3265))
* **context:** give task candidates their links instead of a fixed graph hop ([#2549](https://github.com/Artexis10/exomem/issues/2549)) ([00e6553](https://github.com/Artexis10/exomem/commit/00e6553b1f0cd14223cb02f76f84b9b6e8bcbd19))
* **media:** let the caller choose image size up to the original and crop a region ([#2535](https://github.com/Artexis10/exomem/issues/2535)) ([d840c9d](https://github.com/Artexis10/exomem/commit/d840c9d064c67c96d7f7e3a4de3960246fe6520f))
* **media:** name the notes behind an unknown media allowance and report the two storage meters ([#2482](https://github.com/Artexis10/exomem/issues/2482)) ([49033a4](https://github.com/Artexis10/exomem/commit/49033a4cbf6e9d2ada19bf13917dd8b530402d1d))
* **setup:** ship a learning instruction so agents recall and save what they learn ([#2543](https://github.com/Artexis10/exomem/issues/2543)) ([d791a26](https://github.com/Artexis10/exomem/commit/d791a26b4b77c3043a06143a7f306e4d51550d3f))
* **vault-store:** add the store-mode contract behind an off release gate ([#2541](https://github.com/Artexis10/exomem/issues/2541)) ([4c1e9d8](https://github.com/Artexis10/exomem/commit/4c1e9d885cb3bc7cf1fe6317cca857efb364c16e))
* **vault-store:** keep pages out of the collection replica and refuse stale Markdown in store mode ([#2542](https://github.com/Artexis10/exomem/issues/2542)) ([3d7ca55](https://github.com/Artexis10/exomem/commit/3d7ca55d9948a33a34ad3b51616976a97ac64e1f))


### Bug Fixes

* **capture:** save a stated affiliation when the queued match is unconfirmed ([#2547](https://github.com/Artexis10/exomem/issues/2547)) ([a75947a](https://github.com/Artexis10/exomem/commit/a75947aaa663b3edde5eb49149119f12c744d5ac))
* **collection-store:** break the wait cycle between a tick and a boundary holder ([#2512](https://github.com/Artexis10/exomem/issues/2512)) ([665fc74](https://github.com/Artexis10/exomem/commit/665fc74a363cd2396c7cb56e1b7a6910815c8b0e))
* **dreamer:** keep upkeep running under a slow index backlog ([#2538](https://github.com/Artexis10/exomem/issues/2538)) ([5ef0b6a](https://github.com/Artexis10/exomem/commit/5ef0b6a8a174801aac716021c178a428bcf67132))
* **relations:** accept a confirmed queued relation from its suggestion ([#2536](https://github.com/Artexis10/exomem/issues/2536)) ([0fbf395](https://github.com/Artexis10/exomem/commit/0fbf3953376bef724d031d2e36db29e99054a704))


### Performance

* **governance:** check that a path exists before a restricted writer's inbox ([#2475](https://github.com/Artexis10/exomem/issues/2475)) ([79f880b](https://github.com/Artexis10/exomem/commit/79f880b0dad91730c6af227a4d49317fc315945f))
* **lexstore:** rebuild unit ranking statistics only for parents that changed ([#2531](https://github.com/Artexis10/exomem/issues/2531)) ([923190c](https://github.com/Artexis10/exomem/commit/923190c29e9a056e0533e1c1b4ef6a225dc2eb8a))

## [0.164.1](https://github.com/Artexis10/exomem/compare/v0.164.0...v0.164.1) (2026-11-08)


### Bug Fixes

* **episodes:** name record_episode in recap-kind refusals ([#2529](https://github.com/Artexis10/exomem/issues/2529)) ([fcad3b6](https://github.com/Artexis10/exomem/commit/fcad3b6df19518506bc673f8293ffb4b2fa62d4d))


### Performance

* **recall:** time each task-context stage so a slow recall names its cause ([#2528](https://github.com/Artexis10/exomem/issues/2528)) ([20c444c](https://github.com/Artexis10/exomem/commit/20c444c068b10d667c2e38e7f337ab584fac611c))

## [0.164.0](https://github.com/Artexis10/exomem/compare/v0.163.1...v0.164.0) (2026-11-08)


### Features

* **media:** show stored images to agents and shorten download links ([#2522](https://github.com/Artexis10/exomem/issues/2522)) ([42f4a3a](https://github.com/Artexis10/exomem/commit/42f4a3a3cd83c294d1a85b810b6562fa4c04f5cb))


### Bug Fixes

* **media:** keep the media supervisor alive while the identity guard is busy ([#2509](https://github.com/Artexis10/exomem/issues/2509)) ([a6f3ca0](https://github.com/Artexis10/exomem/commit/a6f3ca03b2700aa5bb5e3a63e2529e3956c4fb8d))
* **recall:** lead task context with the compiled note, and ask for a recap at each landing ([#2524](https://github.com/Artexis10/exomem/issues/2524)) ([ce67a3b](https://github.com/Artexis10/exomem/commit/ce67a3b72d6e6be7e7a37852bd554358220c6139))
* **taxonomy:** register a second domain under the real heading, not the header comment ([#2516](https://github.com/Artexis10/exomem/issues/2516)) ([1fe255e](https://github.com/Artexis10/exomem/commit/1fe255ed270275745cc404ee7bf25a04f38dcec3))

## [0.163.1](https://github.com/Artexis10/exomem/compare/v0.163.0...v0.163.1) (2026-11-07)


### Bug Fixes

* **activation:** carry the relation, adoption and delivery capture routes ([#2503](https://github.com/Artexis10/exomem/issues/2503)) ([5748764](https://github.com/Artexis10/exomem/commit/57487646911ceb5db94e98c07fbdd3726d4d9cb9))
* **cellctl:** refuse an empty volume passphrase for a per-cell key class ([#2490](https://github.com/Artexis10/exomem/issues/2490)) ([ddbba31](https://github.com/Artexis10/exomem/commit/ddbba3126125dcee6496dcfe6aeeb94b1beafa67))
* **media:** keep the media supervisor alive while the job ledger is held ([#2502](https://github.com/Artexis10/exomem/issues/2502)) ([d03c38f](https://github.com/Artexis10/exomem/commit/d03c38f5269f6ac211a67d4415fc2cea8c7fcb61))
* **plugins:** keep network sending out of the Cloud hook scripts ([#2513](https://github.com/Artexis10/exomem/issues/2513)) ([c1e300a](https://github.com/Artexis10/exomem/commit/c1e300a936a72994c02bdb4df991cb8edd770abe))

## [0.163.0](https://github.com/Artexis10/exomem/compare/v0.162.0...v0.163.0) (2026-11-07)


### ⚠ BREAKING CHANGES

* **review:** The `scope_divergence` structure suggestion and the `scope_divergence_semantic` audit category are removed; a caller that selects the audit category gets the unknown-category refusal. Compiled writes now ask one `note_cohesion` question when a page reaches a size step, and pages past a step form a review backlog. The due-state projection rebuilds once after upgrade.

### Features

* **activation:** deliver the live capture policy to every session ([#2498](https://github.com/Artexis10/exomem/issues/2498)) ([49e03a6](https://github.com/Artexis10/exomem/commit/49e03a6b2f721f088a61dc72dd64adc51cc6cc79))
* **episode:** track recap citation coverage at session close ([#2391](https://github.com/Artexis10/exomem/issues/2391)) ([0a7aa80](https://github.com/Artexis10/exomem/commit/0a7aa80fd249fd1ef2c14e6214163f8298c9a5f2))
* **projected-search:** find text anywhere in a long Source through the governed catalog ([#2486](https://github.com/Artexis10/exomem/issues/2486)) ([d16b911](https://github.com/Artexis10/exomem/commit/d16b91119f92bbe3391194d4d99718d06a025694))
* **reconcile:** hold the mutation boundary per phase, not per run ([#2497](https://github.com/Artexis10/exomem/issues/2497)) ([0d9c02b](https://github.com/Artexis10/exomem/commit/0d9c02b23ab1fccf1a860f27c87bfb6d060a49af))
* **review:** ask one cohesion question when a compiled note reaches a size step ([300f8fe](https://github.com/Artexis10/exomem/commit/300f8fec506a35304de5f955f4644e3a362e3b1e))


### Bug Fixes

* **context:** keep owner task discovery on an enrolled collection store ([#2496](https://github.com/Artexis10/exomem/issues/2496)) ([01c2547](https://github.com/Artexis10/exomem/commit/01c25471c1052c4428f49277ec4068d8d2c3c95f))
* **import:** finish removes the text it filed and reports only what needs the person ([#2491](https://github.com/Artexis10/exomem/issues/2491)) ([6f6565b](https://github.com/Artexis10/exomem/commit/6f6565b434c867be05baf82027139196a96a1b01))
* **media:** finish the pause, upload and part-hit follow-ups ([#2499](https://github.com/Artexis10/exomem/issues/2499)) ([93031dd](https://github.com/Artexis10/exomem/commit/93031dda90c336b8c69dae4addd637eacfd8b26c))
* **media:** requeue each runtime-blocked row with its own page ([#2500](https://github.com/Artexis10/exomem/issues/2500)) ([3704215](https://github.com/Artexis10/exomem/commit/37042153dbe6d1aadbcc1c2e7168f763eca5f68b))
* **media:** requeue runtime-blocked rows on the media supervisor ([#2501](https://github.com/Artexis10/exomem/issues/2501)) ([7497fb8](https://github.com/Artexis10/exomem/commit/7497fb80b46213f7bf9770f65e59e379a8d2385b))
* **media:** retry requeues the blocked CLIP stage of a completed artifact ([#2480](https://github.com/Artexis10/exomem/issues/2480)) ([e4a6f8a](https://github.com/Artexis10/exomem/commit/e4a6f8acc3fe0fa1b048f512b60013a4d15ed3dc))
* **upgrade:** settle a graph snapshot the standby proved unusable ([#2495](https://github.com/Artexis10/exomem/issues/2495)) ([e899217](https://github.com/Artexis10/exomem/commit/e8992177f952f2fcd1834dcdd0aef6d80a8407ff))


### Performance

* **artifacts:** store a fresh media original with its page already pending ([#2494](https://github.com/Artexis10/exomem/issues/2494)) ([370b95a](https://github.com/Artexis10/exomem/commit/370b95ac72fdbbac8ef3365c3633719eb1f1d6d1))
* **containers:** share one vault root object across container memo keys ([#2493](https://github.com/Artexis10/exomem/issues/2493)) ([8bd04f5](https://github.com/Artexis10/exomem/commit/8bd04f547358692668c5ac049e47fb98b18e698d))
* **due-state:** keep collection candidates out of each write's projection save ([#2489](https://github.com/Artexis10/exomem/issues/2489)) ([793608a](https://github.com/Artexis10/exomem/commit/793608ae68419854335c24bd790ed669bf0ce3bd))
* **recall:** fill both scopes' recall rows in one unordered pass ([#2483](https://github.com/Artexis10/exomem/issues/2483)) ([cb1583f](https://github.com/Artexis10/exomem/commit/cb1583f0b2b68137c754f4bad169d9bbc6e83f5d))

## [0.162.0](https://github.com/Artexis10/exomem/compare/v0.161.1...v0.162.0) (2026-11-06)


### ⚠ BREAKING CHANGES

* **import:** resume interrupted apply and bound run status ([#2424](https://github.com/Artexis10/exomem/issues/2424))

### Features

* bind preserved material to episodes ([#2443](https://github.com/Artexis10/exomem/issues/2443)) ([7e613c9](https://github.com/Artexis10/exomem/commit/7e613c95d25152e3b7ee080c2278d43c9c5552c7))
* **context:** recognize tasks and carry current guidance and methods ([#2404](https://github.com/Artexis10/exomem/issues/2404)) ([aacf82f](https://github.com/Artexis10/exomem/commit/aacf82f85b93d8439f29bf3c92350228ad46a5ce))
* **edit:** require expected_hash for every whole-body edit ([#2470](https://github.com/Artexis10/exomem/issues/2470)) ([da42ff9](https://github.com/Artexis10/exomem/commit/da42ff9395b9db849d4818716d04a3a160bc1ac4))
* **episode:** execute native preservation and planning leaves ([#2448](https://github.com/Artexis10/exomem/issues/2448)) ([1e47e94](https://github.com/Artexis10/exomem/commit/1e47e940a048f108d82b6ceb8f30cd768364f696))
* **episode:** prove stopped store-sealed attempts uncommitted ([#2454](https://github.com/Artexis10/exomem/issues/2454)) ([d9c0c43](https://github.com/Artexis10/exomem/commit/d9c0c43d3a6b6ed56f4b06e0b9452cef2fbf3c44))
* **episode:** retry a native preservation attempt that never began publishing ([#2458](https://github.com/Artexis10/exomem/issues/2458)) ([0081d0c](https://github.com/Artexis10/exomem/commit/0081d0cac0014bc62fb5ec0a078d6bf240a49b87))
* **preservation:** preserve signed containers and governed document payloads ([#2434](https://github.com/Artexis10/exomem/issues/2434)) ([f03d7be](https://github.com/Artexis10/exomem/commit/f03d7be34f4592d0242f6b75568e442eabf96df4))


### Bug Fixes

* **audit:** bound work and preserve incomplete coverage ([#2425](https://github.com/Artexis10/exomem/issues/2425)) ([bf21380](https://github.com/Artexis10/exomem/commit/bf2138070d91507cf0dbf7bb4568c13bf509e29f))
* bind deleted-source coverage to retained bytes ([#2430](https://github.com/Artexis10/exomem/issues/2430)) ([c094775](https://github.com/Artexis10/exomem/commit/c0947751964e56eefee0e6533e37369c1ec49192))
* **check_memory:** make the store preflight callable; archive two live-checked OpenSpec changes ([#2460](https://github.com/Artexis10/exomem/issues/2460)) ([ee5525e](https://github.com/Artexis10/exomem/commit/ee5525ea0d09da1b379525d34d7cbc7b9d852adc))
* **context:** restore activation latency for released-corpus callers ([#2451](https://github.com/Artexis10/exomem/issues/2451)) ([756c6a1](https://github.com/Artexis10/exomem/commit/756c6a13c31f332b80604c1e5151170b605a4519))
* **e2e:** observe memory during derived summary imports ([#2440](https://github.com/Artexis10/exomem/issues/2440)) ([cd05fb0](https://github.com/Artexis10/exomem/commit/cd05fb01ed16dc9e71503da3da653e8e69089972))
* **errors:** name the serving surface's tools in remediations ([#2472](https://github.com/Artexis10/exomem/issues/2472)) ([b37a628](https://github.com/Artexis10/exomem/commit/b37a628d1ec76f8bc8922a654a821b13341d0988))
* **graph:** repair complete topology before rewriting sources ([#2444](https://github.com/Artexis10/exomem/issues/2444)) ([5546bdd](https://github.com/Artexis10/exomem/commit/5546bdde433739c60e50a2c799af144ce918b970))
* **import:** resume interrupted apply and bound run status ([#2424](https://github.com/Artexis10/exomem/issues/2424)) ([c8a718a](https://github.com/Artexis10/exomem/commit/c8a718a7fd4c3b59ad68b81198bef268571f9f25))
* keep store maintenance from convoying a write, and attach relevant due advice through anchor links ([#2457](https://github.com/Artexis10/exomem/issues/2457)) ([c0223ec](https://github.com/Artexis10/exomem/commit/c0223ecee5efdf5855e125e1142d6a7b8d70d50a))
* **latency:** bind fixture initialization to its library caller ([#2433](https://github.com/Artexis10/exomem/issues/2433)) ([fff5856](https://github.com/Artexis10/exomem/commit/fff5856476fbe96d5f7bfd18a16a9002e80eb77c))
* **plugins:** ship the Claude directory edition without command hooks ([#2464](https://github.com/Artexis10/exomem/issues/2464)) ([c0d9724](https://github.com/Artexis10/exomem/commit/c0d9724c37f87a47d13ec7662db3e3ae6ed48ef9))
* recover retired episode inputs and canonical planning reviews ([#2435](https://github.com/Artexis10/exomem/issues/2435)) ([59b528a](https://github.com/Artexis10/exomem/commit/59b528a29ee95f5c18c8bf5293f2b2926b04c2af))
* **rehearsal:** repair the local-storage drill and record provider qualification ([#2461](https://github.com/Artexis10/exomem/issues/2461)) ([75ea18e](https://github.com/Artexis10/exomem/commit/75ea18edc92eadd711d6bd33828b99ddbcdb3802))
* retain complete graph context across withheld repairs ([#2426](https://github.com/Artexis10/exomem/issues/2426)) ([10e75be](https://github.com/Artexis10/exomem/commit/10e75be0481fb4063bb7bf983b8410dc8a9e9d56))
* **search:** bound a matched passage by characters ([#2462](https://github.com/Artexis10/exomem/issues/2462)) ([b02b904](https://github.com/Artexis10/exomem/commit/b02b904fcb9ba50b10880b7e3842ad51f2866694))
* **state:** default new state families to no vault migration ([#2452](https://github.com/Artexis10/exomem/issues/2452)) ([c9eed9b](https://github.com/Artexis10/exomem/commit/c9eed9b5dbd248e0a44af2ef9697f102891306ac))
* **state:** keep the served-context store out of the state migration set ([#2450](https://github.com/Artexis10/exomem/issues/2450)) ([6efc93f](https://github.com/Artexis10/exomem/commit/6efc93fce4c193bebee199ac2f61cc20239a908e))


### Performance

* attribute collection reads and call observation costs ([#2437](https://github.com/Artexis10/exomem/issues/2437)) ([9d1aff0](https://github.com/Artexis10/exomem/commit/9d1aff0a84ebf49629fcbb370c3e5c46aacf5de7))
* **origin:** decide the owner before the policy read ([#2453](https://github.com/Artexis10/exomem/issues/2453)) ([df8a0be](https://github.com/Artexis10/exomem/commit/df8a0be21da78a37c173cc0451623511696efd76))
* **records:** remove duplicate work from the collection list ([#2449](https://github.com/Artexis10/exomem/issues/2449)) ([372a808](https://github.com/Artexis10/exomem/commit/372a808cdbc4d3d9362a815df088fd56ea18601a))
* stage store projection and streamline inventory reads ([#2441](https://github.com/Artexis10/exomem/issues/2441)) ([db788bb](https://github.com/Artexis10/exomem/commit/db788bbc6be989e76fb1b410a1a6a8580bd9322e))

## [0.161.1](https://github.com/Artexis10/exomem/compare/v0.161.0...v0.161.1) (2026-11-05)


### Bug Fixes

* **cache:** synchronize page residency status ([#2419](https://github.com/Artexis10/exomem/issues/2419)) ([a1e95d3](https://github.com/Artexis10/exomem/commit/a1e95d34dc52121f6356664132e00e94b4a43bef))
* **recall:** reuse role state during advisory rebuilds ([#2422](https://github.com/Artexis10/exomem/issues/2422)) ([978a623](https://github.com/Artexis10/exomem/commit/978a62389600c25e81b0ae297a31a54af468e648))

## [0.161.0](https://github.com/Artexis10/exomem/compare/v0.160.0...v0.161.0) (2026-11-05)


### Features

* **cloud:** record metadata access and constrain routine deployments ([#2415](https://github.com/Artexis10/exomem/issues/2415)) ([90c8590](https://github.com/Artexis10/exomem/commit/90c8590d5d8c03f410f107814ee186d2c33ee695))
* **media:** serve bounded video frames on selected Cloud cells ([#2412](https://github.com/Artexis10/exomem/issues/2412)) ([b36d68e](https://github.com/Artexis10/exomem/commit/b36d68e1e382a819af48a98fadafd7205e50ac32))
* **sensing:** route audit readings through the shared queue ([#2409](https://github.com/Artexis10/exomem/issues/2409)) ([aa3cd56](https://github.com/Artexis10/exomem/commit/aa3cd56071f8d79046d1f67227aebbaa6b7ae683))


### Bug Fixes

* **latency:** keep paused comparisons from claiming absolute acceptance ([#2408](https://github.com/Artexis10/exomem/issues/2408)) ([6350e86](https://github.com/Artexis10/exomem/commit/6350e8661414d86b4119613efe36db40c16dee29))
* **latency:** observe prepared reads without pausing workers ([#2411](https://github.com/Artexis10/exomem/issues/2411)) ([8d130e8](https://github.com/Artexis10/exomem/commit/8d130e885c916204def4d8aa90fbb2e6d05111b8))
* **maintenance:** exclude protected pages from identity backfill ([#2418](https://github.com/Artexis10/exomem/issues/2418)) ([28c2a70](https://github.com/Artexis10/exomem/commit/28c2a70d3462dd31bb3db6949266492613b996f8))
* **media:** keep supervisor alive after transient store refusals ([#2413](https://github.com/Artexis10/exomem/issues/2413)) ([17f91c3](https://github.com/Artexis10/exomem/commit/17f91c3b55638d30fed12dcc7df896c6f5ebdc71))
* **recall:** bound warm admitted lexical work to matching paths ([#2414](https://github.com/Artexis10/exomem/issues/2414)) ([f72f755](https://github.com/Artexis10/exomem/commit/f72f755977816832824a5005de0ad9b9310f1044))
* **recall:** reuse parent links during pending writes ([#2416](https://github.com/Artexis10/exomem/issues/2416)) ([166f89b](https://github.com/Artexis10/exomem/commit/166f89b5451b9e163d88d1dde738f6a73feb7994))
* **sqlite:** keep sidecar validation reliable under concurrent cleanup ([#2417](https://github.com/Artexis10/exomem/issues/2417)) ([fe85d8c](https://github.com/Artexis10/exomem/commit/fe85d8c8208b982919bc9d5c80554f72452dc908))

## [0.160.0](https://github.com/Artexis10/exomem/compare/v0.159.0...v0.160.0) (2026-11-04)


### Features

* **governance:** close unclassified content and confine restricted writes ([#2403](https://github.com/Artexis10/exomem/issues/2403)) ([14ce4a5](https://github.com/Artexis10/exomem/commit/14ce4a567b0309ed74618200773a3ec97af3215d))

## [0.159.0](https://github.com/Artexis10/exomem/compare/v0.158.1...v0.159.0) (2026-11-04)


### Features

* **relations:** offer specific relations and promote referents without nudges ([#2256](https://github.com/Artexis10/exomem/issues/2256)) ([05e90fe](https://github.com/Artexis10/exomem/commit/05e90fe02287de72040e4e5e03993de0a89614b9))


### Bug Fixes

* **cellctl:** make restic retention forget old snapshots ([#2372](https://github.com/Artexis10/exomem/issues/2372)) ([a08b6bb](https://github.com/Artexis10/exomem/commit/a08b6bb6882bd19000faf3f22ccaf202a468ca0d))
* **cellctl:** restore shell quoting import for backup jobs ([#2397](https://github.com/Artexis10/exomem/issues/2397)) ([768ee25](https://github.com/Artexis10/exomem/commit/768ee257b104d4d6f91994749726201f393fbd75))
* **cloud:** recover imports and preserve filed destinations ([#2401](https://github.com/Artexis10/exomem/issues/2401)) ([117154e](https://github.com/Artexis10/exomem/commit/117154ed7ac8fe2b790650c91a78969905b8f072))
* restore backup rendering and specify activation context ([#2399](https://github.com/Artexis10/exomem/issues/2399)) ([16d912d](https://github.com/Artexis10/exomem/commit/16d912d6bce8450f57f8a1d7d5856bdeaf22faf9))
* verify stored bytes before artifact deduplication ([#2402](https://github.com/Artexis10/exomem/issues/2402)) ([4db00f9](https://github.com/Artexis10/exomem/commit/4db00f9c4771bc2c10b0bc6b2e4acc414de5146e))

## [0.158.1](https://github.com/Artexis10/exomem/compare/v0.158.0...v0.158.1) (2026-11-03)


### Bug Fixes

* **graph:** prove an inherited graph sidecar off a managed request thread ([#2393](https://github.com/Artexis10/exomem/issues/2393)) ([88645cb](https://github.com/Artexis10/exomem/commit/88645cb7843e91f30e06893cf362dcbba4c1969d))

## [0.158.0](https://github.com/Artexis10/exomem/compare/v0.157.1...v0.158.0) (2026-11-03)


### Features

* **readiness:** serve a catalogue lag once the warm has proved its catalogue ([#2385](https://github.com/Artexis10/exomem/issues/2385)) ([0874c34](https://github.com/Artexis10/exomem/commit/0874c34b76678010d79d0494e5aad343d922f723))


### Bug Fixes

* **contract:** name the store in write results and the session bootstrap ([#2382](https://github.com/Artexis10/exomem/issues/2382)) ([83ffcfd](https://github.com/Artexis10/exomem/commit/83ffcfd3d184c2c89dd43f3359892334c5f8fe34))
* **contract:** report partial and already-stored writes honestly in user_summary ([#2376](https://github.com/Artexis10/exomem/issues/2376)) ([4b3e9fe](https://github.com/Artexis10/exomem/commit/4b3e9fe97741d73a432bf86816f0e9342701e073))
* **dreamer:** run upkeep on a busy vault, in quiet mode and in Cloud cells ([#2386](https://github.com/Artexis10/exomem/issues/2386)) ([b5593a6](https://github.com/Artexis10/exomem/commit/b5593a64dec1da72aab3c69ccfd3542d82b82bf6))
* **standby:** keep the graph proof through a re-proof, and apply the watcher's lexical change first ([#2384](https://github.com/Artexis10/exomem/issues/2384)) ([9c419ae](https://github.com/Artexis10/exomem/commit/9c419aef684eb9d76809027d287e3d86af5f1a4f))
* **standby:** re-prove a snapshot published after the proof at promotion, so writes are admitted ([#2390](https://github.com/Artexis10/exomem/issues/2390)) ([228e78b](https://github.com/Artexis10/exomem/commit/228e78bec5835650b287c27ebc88662b14281bff))


### Performance

* **import:** patch the corpus resolver per commit and write the run object compactly ([#2388](https://github.com/Artexis10/exomem/issues/2388)) ([b72c88e](https://github.com/Artexis10/exomem/commit/b72c88e691ec7a6d0772dfa28d1fa772315c2c61))

## [0.157.1](https://github.com/Artexis10/exomem/compare/v0.157.0...v0.157.1) (2026-11-02)


### Bug Fixes

* **standby:** adopt this release's catalogue on an upgrade instead of rebuilding the old one ([#2380](https://github.com/Artexis10/exomem/issues/2380)) ([4b6d0ef](https://github.com/Artexis10/exomem/commit/4b6d0ef3856e8d3d4168cc96eeaf0249c86e278c))

## [0.157.0](https://github.com/Artexis10/exomem/compare/v0.156.0...v0.157.0) (2026-11-02)


### Features

* **cloud:** move object-store key creation to a key custodian ([#2333](https://github.com/Artexis10/exomem/issues/2333)) ([acf3e5e](https://github.com/Artexis10/exomem/commit/acf3e5ed7ae67b2bde0ed3c78e47e549169af2b9))
* **cloud:** verify a gateway proof on every cell and relay operation grants to Jobs ([#2366](https://github.com/Artexis10/exomem/issues/2366)) ([9011ef1](https://github.com/Artexis10/exomem/commit/9011ef1bd9d23b4a9e307b2d53e58a65a1884585))
* **extraction:** make every extracted document fully searchable as one document ([#2351](https://github.com/Artexis10/exomem/issues/2351)) ([43c61d9](https://github.com/Artexis10/exomem/commit/43c61d946f4610cabff9b8bc8bdbf962964ae0de))
* **maintenance:** run a remote maintenance preview as a read-only job ([#2332](https://github.com/Artexis10/exomem/issues/2332)) ([7222bee](https://github.com/Artexis10/exomem/commit/7222bee338b71469bbff7615f363c8c9d8dd8f6a))
* **media:** drain a turned-off cell's store and report a final evicted count ([#2346](https://github.com/Artexis10/exomem/issues/2346)) ([962f147](https://github.com/Artexis10/exomem/commit/962f147bec46d4a10a3faa897337e8036389b82f))
* **media:** serve original downloads from a held handle and release it on disconnect ([#2338](https://github.com/Artexis10/exomem/issues/2338)) ([83ab1ca](https://github.com/Artexis10/exomem/commit/83ab1ca2311b4cdde1223bfed88b6e1530358517))


### Bug Fixes

* **collections:** one store request per decision shape, and reads that survive unrelated boundary holders ([#2224](https://github.com/Artexis10/exomem/issues/2224)) ([4c57c85](https://github.com/Artexis10/exomem/commit/4c57c8591e47c2d6d3ca5a9223f2e464f141488c))
* **governance:** govern a scene frame by its video as well as its own scopes ([#2375](https://github.com/Artexis10/exomem/issues/2375)) ([f78205a](https://github.com/Artexis10/exomem/commit/f78205ae892a6a1239cd62df51df139f5c1c01b0))
* **graph:** retry a batch that lost a commit race instead of replaying every receipt ([#2359](https://github.com/Artexis10/exomem/issues/2359)) ([a4451a3](https://github.com/Artexis10/exomem/commit/a4451a314fb5bbe014140303d00c875b9faeaafb))
* **import:** keep an import's apply calls from slowing as the vault grows ([#2374](https://github.com/Artexis10/exomem/issues/2374)) ([5bb1d5c](https://github.com/Artexis10/exomem/commit/5bb1d5c084ada4ebd4c02c282061377d73c419cb))
* **index:** treat a missing embedding backend as a complete upsert ([#2357](https://github.com/Artexis10/exomem/issues/2357)) ([e370267](https://github.com/Artexis10/exomem/commit/e3702676bf8c2c23855097b9a7263d83c4ae711b))
* **lexstore:** name why a catch-up declined on its finish line ([#2354](https://github.com/Artexis10/exomem/issues/2354)) ([e4cee1d](https://github.com/Artexis10/exomem/commit/e4cee1d9cab6ba7477f84f0e9ec2bec2c049d733))
* **locks:** re-land reserved-gate read path with a bounded timing map ([#2362](https://github.com/Artexis10/exomem/issues/2362)) ([8822104](https://github.com/Artexis10/exomem/commit/88221048847764282d4eda86e9c0b1eefa0c89c4))
* **query:** compare a declared string field as a whole string ([#2348](https://github.com/Artexis10/exomem/issues/2348)) ([ce39c4e](https://github.com/Artexis10/exomem/commit/ce39c4e741213aaf6eac28af7c9cc90b54f8cf06))
* **rehearsal:** score raw data honestly in the raw-import mode ([#2326](https://github.com/Artexis10/exomem/issues/2326)) ([25c21fe](https://github.com/Artexis10/exomem/commit/25c21fe18fd9d697d75518cb7437ffb0ee21c610))
* **sqlite:** keep this process's SQLite locks when Exomem checks a sidecar's identity ([#2377](https://github.com/Artexis10/exomem/issues/2377)) ([825eb7d](https://github.com/Artexis10/exomem/commit/825eb7d8a5b5c64fc25137ed351248706b9f4a2d))
* **writes:** captures wait out a busy boundary, and credential issuance takes none ([#2328](https://github.com/Artexis10/exomem/issues/2328)) ([5e1d251](https://github.com/Artexis10/exomem/commit/5e1d251b4f3485eac8fe88639f08d81b40d41197))
* **writes:** lead write results with a plain outcome and name the exact field a refusal needs ([#2355](https://github.com/Artexis10/exomem/issues/2355)) ([10fb2ad](https://github.com/Artexis10/exomem/commit/10fb2ad4a06c3c66ec8398733b9b0a25a5c7999a))


### Performance

* **activation:** measure the turn slice as the server runs it, and skip a stat per admitted page ([#2371](https://github.com/Artexis10/exomem/issues/2371)) ([df6d288](https://github.com/Artexis10/exomem/commit/df6d288295a0c93e4db69753aed98f5b8888d3a1))
* **collection-store:** cut repeated guard work on store reads ([#2360](https://github.com/Artexis10/exomem/issues/2360)) ([ed1273e](https://github.com/Artexis10/exomem/commit/ed1273ede3c300c63381172a9510871362206de9))
* **graph:** recheck a folding proof by stat generation and prove each folder once per walk ([#2379](https://github.com/Artexis10/exomem/issues/2379)) ([7d0d256](https://github.com/Artexis10/exomem/commit/7d0d256b52e8b627415e2ae2db5714f98242bd58))
* **lease:** keep an idle single-host lease by default ([#2356](https://github.com/Artexis10/exomem/issues/2356)) ([fc425f0](https://github.com/Artexis10/exomem/commit/fc425f0ec6603da05c9b48892ef3de716a181b7a))
* **semantic-contract:** stop re-deriving every page's facts when a stale edit revalidates ([#2342](https://github.com/Artexis10/exomem/issues/2342)) ([9cfd767](https://github.com/Artexis10/exomem/commit/9cfd767bf130e308e11de17b89130017d47f30ff))
* **write:** revalidate a stale edit before the boundary and keep CLIP commits from staling stamps ([#2349](https://github.com/Artexis10/exomem/issues/2349)) ([72b412a](https://github.com/Artexis10/exomem/commit/72b412a8ae699f8bf2bdaa5cfc843668eec76839))

## [0.156.0](https://github.com/Artexis10/exomem/compare/v0.155.0...v0.156.0) (2026-11-02)


### Features

* **cloud:** report which credential a request used and check grants and destinations ([#2334](https://github.com/Artexis10/exomem/issues/2334)) ([f19d6da](https://github.com/Artexis10/exomem/commit/f19d6da4c16d00499ecb54822b6c1665f3e5b0d3))


### Bug Fixes

* **activation:** count a shared name word once in graph corroboration ([#2350](https://github.com/Artexis10/exomem/issues/2350)) ([667e477](https://github.com/Artexis10/exomem/commit/667e47775ebecfda40283a87348df34a99226e9e))
* **benchmarks:** score both referent false-precision fields and refuse loose role bindings ([#2337](https://github.com/Artexis10/exomem/issues/2337)) ([7c2f5b5](https://github.com/Artexis10/exomem/commit/7c2f5b57f207ab880437a325adfb941241c9814e))
* **capture:** extract the text of a captured Markdown original ([#2329](https://github.com/Artexis10/exomem/issues/2329)) ([5aa0597](https://github.com/Artexis10/exomem/commit/5aa05974fa1d642654b06cacb79682e1c4690530))
* **governance:** answer withheld items like missing ones on link, compile and dataset doors ([#2330](https://github.com/Artexis10/exomem/issues/2330)) ([8d9b6c3](https://github.com/Artexis10/exomem/commit/8d9b6c3d049ad85237db5ac3f109c6641e5e982a))
* **graph:** let the standby's cold proof converge under live writes ([#2343](https://github.com/Artexis10/exomem/issues/2343)) ([cc9e1e0](https://github.com/Artexis10/exomem/commit/cc9e1e0a5c51d1084589467e18e8bf9d6f684a64))
* **hooks:** evict the oldest checkpoint sessions when the prune catalog is full ([#2341](https://github.com/Artexis10/exomem/issues/2341)) ([813d354](https://github.com/Artexis10/exomem/commit/813d354116fc67aea597b38b7769f603505bc086))
* **latency-gate:** prepare private arms from a real vault copy ([#2347](https://github.com/Artexis10/exomem/issues/2347)) ([67a19a4](https://github.com/Artexis10/exomem/commit/67a19a4d4cb2627d332279c932b84b5cc15af335))
* **lexstore:** defer observed rewrites so a full repair publishes under sustained imports ([#2322](https://github.com/Artexis10/exomem/issues/2322)) ([2d3e7d1](https://github.com/Artexis10/exomem/commit/2d3e7d1b0e87770a1ee16cc3201f272f86a7a81b))
* **recall:** exempt media sidecars from the source penalty in every ranking path ([#2336](https://github.com/Artexis10/exomem/issues/2336)) ([20beb91](https://github.com/Artexis10/exomem/commit/20beb9160c79d054050fa3f8991de3f850db646e))
* **search:** show images only when their text or picture answers the question ([#2321](https://github.com/Artexis10/exomem/issues/2321)) ([c6d3568](https://github.com/Artexis10/exomem/commit/c6d3568c5ff1592092c18f9b255ccd8d400e6a3d))


### Performance

* **collections:** bound each derived-rows hold by batch rows, not by the last pace ([#2324](https://github.com/Artexis10/exomem/issues/2324)) ([7abae22](https://github.com/Artexis10/exomem/commit/7abae22640419669a27d5877408bfcdc40430237))
* **entity-recurrence:** serve entity_recurrence-only audits from persisted per-page evidence ([#2344](https://github.com/Artexis10/exomem/issues/2344)) ([3320926](https://github.com/Artexis10/exomem/commit/332092646f7fcc9a0e0a8694fd36a316401ff9f7))
* **mcp:** release MCP results through one terminal filter pass, and read enrollment once per scope ([#2339](https://github.com/Artexis10/exomem/issues/2339)) ([35d3581](https://github.com/Artexis10/exomem/commit/35d35816af5c9b14ff33a3af1540374aed8daee2))

## [0.155.0](https://github.com/Artexis10/exomem/compare/v0.154.0...v0.155.0) (2026-11-01)


### Features

* **activation:** let the maps turn slice read the conversation ([#2243](https://github.com/Artexis10/exomem/issues/2243)) ([6c29ea4](https://github.com/Artexis10/exomem/commit/6c29ea4904217cb6eb143b654d576a3670654be9))
* **cloud-import:** send folders larger than a cell in windows, with window status and tool text ([#2300](https://github.com/Artexis10/exomem/issues/2300)) ([e99c8dc](https://github.com/Artexis10/exomem/commit/e99c8dc375f58acd2b229ab8c65f811b6f6a865c))
* **cloud:** add the cell-data object-store account and the key watcher ([#2327](https://github.com/Artexis10/exomem/issues/2327)) ([4af12b8](https://github.com/Artexis10/exomem/commit/4af12b8dd5a543087b43d03c621a915d98286999))
* **import:** make text in any encoding searchable ([#2311](https://github.com/Artexis10/exomem/issues/2311)) ([978b1e9](https://github.com/Artexis10/exomem/commit/978b1e9369e2821ccd6f3e21bf64ead7cb131c54))


### Bug Fixes

* **adoption:** find each Unicode twin as its own earlier import on a rerun ([#2314](https://github.com/Artexis10/exomem/issues/2314)) ([6aef463](https://github.com/Artexis10/exomem/commit/6aef46359c428764e72ac105fce5b952af0219d5))
* **benchmarks:** hold organisation replay sessions until the server's warm-up is over ([#2319](https://github.com/Artexis10/exomem/issues/2319)) ([3a14ee5](https://github.com/Artexis10/exomem/commit/3a14ee5d2da071728704170149c744c328eb8994))
* **benchmarks:** read wrapped refusals and follow the draft when seeding replay notes ([#2274](https://github.com/Artexis10/exomem/issues/2274)) ([44df21d](https://github.com/Artexis10/exomem/commit/44df21d5302830d3b5eed3726e7636e2cb8a97b9))
* **capture:** keep a captured Source's title, kind and tags when its text is processed ([#2312](https://github.com/Artexis10/exomem/issues/2312)) ([0e54dd3](https://github.com/Artexis10/exomem/commit/0e54dd33c69c83db642c2f7bf252161748cb50d9))
* **cloud-import:** let the CLI settle its own stalled window attempts ([#2310](https://github.com/Artexis10/exomem/issues/2310)) ([88687d0](https://github.com/Artexis10/exomem/commit/88687d0cc83cba9471dff63de3f996b9bad750d6))
* **cloud-plugin:** keep self-hosted credential transport out of Cloud hooks ([#2309](https://github.com/Artexis10/exomem/issues/2309)) ([a702c9c](https://github.com/Artexis10/exomem/commit/a702c9c14b4a5e99e6cc8fde5997ef06d9d3013d))
* **curation:** apply plans whose steps link to earlier steps or are approved late ([#2246](https://github.com/Artexis10/exomem/issues/2246)) ([8f5f6fd](https://github.com/Artexis10/exomem/commit/8f5f6fd7c3080ff219e5fdfd7e5e8b921293e975))
* **curation:** refuse at proposal a step whose leaf validation blocks ([#2323](https://github.com/Artexis10/exomem/issues/2323)) ([17624b2](https://github.com/Artexis10/exomem/commit/17624b2dc353f1f0ddbb489669512feb859e184f))
* **graph:** stop escalating a raced per-path drain to a whole-vault rebuild ([#2301](https://github.com/Artexis10/exomem/issues/2301)) ([f8ca4d8](https://github.com/Artexis10/exomem/commit/f8ca4d8e77a87068dafd67f5875e54262cf8c124))
* **infra:** restore the HCP bootstrap escrow as Terraform state ([#2335](https://github.com/Artexis10/exomem/issues/2335)) ([739f5a4](https://github.com/Artexis10/exomem/commit/739f5a4452da27d6355a385661989ce16e67ed1c))
* **lexstore:** count every registry spelling of a page in the census ([#2299](https://github.com/Artexis10/exomem/issues/2299)) ([b50c74b](https://github.com/Artexis10/exomem/commit/b50c74b9a0922c4535d71acb12372a71492710e9))
* **locks:** keep reads off the reserved-identity gate and name the lock that refused ([#2320](https://github.com/Artexis10/exomem/issues/2320)) ([87fc9a6](https://github.com/Artexis10/exomem/commit/87fc9a68256a057a597fb761a2d1b5a1e45ac9a6))
* **writes:** retry a write whose navigation changed while it waited, and keep waiter slots for requests ([#2297](https://github.com/Artexis10/exomem/issues/2297)) ([161fac7](https://github.com/Artexis10/exomem/commit/161fac78d794351a3f7548a5ad17a30d20007cf5))
* **writes:** retry the writer resolver corpus proof once when a write lands during it ([#2307](https://github.com/Artexis10/exomem/issues/2307)) ([1b0df3e](https://github.com/Artexis10/exomem/commit/1b0df3e2996a3d6e7e44981fa380aaab40d0d2fc))


### Performance

* **collections:** shorten replica publication steps without weakening fencing ([#2232](https://github.com/Artexis10/exomem/issues/2232)) ([22162fe](https://github.com/Artexis10/exomem/commit/22162fe6d466a814d5f0daaa6624b6eed8557503))
* **drain:** take the mutation boundary once per phase and re-prove only batches that still hold a moved page ([#2298](https://github.com/Artexis10/exomem/issues/2298)) ([af60383](https://github.com/Artexis10/exomem/commit/af603838d3fad44e08ea6576b1f416f868851377))
* **query:** bound a descending page's private copy to the request's window ([#2306](https://github.com/Artexis10/exomem/issues/2306)) ([2904188](https://github.com/Artexis10/exomem/commit/2904188de7ac914d06d6a44c5ef1cc0300d8ca07))
* **recall:** rank carries from kept page terms and key statistics on page bytes ([#2237](https://github.com/Artexis10/exomem/issues/2237)) ([d0f73f7](https://github.com/Artexis10/exomem/commit/d0f73f75d7b28c4c6b9547d0de38a4d71cabcb01))

## [0.154.0](https://github.com/Artexis10/exomem/compare/v0.153.1...v0.154.0) (2026-11-01)


### Features

* **adoption:** file imported media by rename, so imports can exceed the cell's free space ([#2284](https://github.com/Artexis10/exomem/issues/2284)) ([dd039a8](https://github.com/Artexis10/exomem/commit/dd039a8bad0ae1cb3dd69bcde4a21808d1ed4592))
* **cellctl:** alert on a cell whose recall catalogue stops advancing ([#2272](https://github.com/Artexis10/exomem/issues/2272)) ([17e8a64](https://github.com/Artexis10/exomem/commit/17e8a6493c5be06e4122eaaff659d364c23af889))
* **cloud-rehearsal:** raw-import mode comparing Cloud with the local journey ([#2290](https://github.com/Artexis10/exomem/issues/2290)) ([42879ce](https://github.com/Artexis10/exomem/commit/42879ce1cd35e604c98ae41b91e870bcc203c6fa))
* **media:** keep a turned-off cell's stored media readable until it drains ([#2271](https://github.com/Artexis10/exomem/issues/2271)) ([085b4d4](https://github.com/Artexis10/exomem/commit/085b4d4cccde9c50d0813e56d9741d24d4074e2c))


### Bug Fixes

* **acceptance:** serve the collection store before direct mode prepares collections ([#2269](https://github.com/Artexis10/exomem/issues/2269)) ([309a3e9](https://github.com/Artexis10/exomem/commit/309a3e99c9fc49062f0bf24bc0896c8ca83499ee))
* **jobs:** read a maintenance job's row and its live state together ([#2291](https://github.com/Artexis10/exomem/issues/2291)) ([3754c9f](https://github.com/Artexis10/exomem/commit/3754c9f19797fe268950d53a4973a18ce55b1f43))
* **lexstore:** converge a full repair under a live import and yield to it ([#2288](https://github.com/Artexis10/exomem/issues/2288)) ([4c6dbcd](https://github.com/Artexis10/exomem/commit/4c6dbcd85b7b5e7825c02f68845b88d7979be45d))
* **media:** let a managed service find and keep the diarizer sidecar ([#2286](https://github.com/Artexis10/exomem/issues/2286)) ([2a5995e](https://github.com/Artexis10/exomem/commit/2a5995e64de9caea23c48da643a959d0120bf9f3))
* **writes:** wait out busy boundaries for CLI writes and file uploads ([#2268](https://github.com/Artexis10/exomem/issues/2268)) ([00af333](https://github.com/Artexis10/exomem/commit/00af33390a0d48b0c06a470fe1adfae7b2794ed4))


### Performance

* **adoption:** file large imports faster and let custody proofs in between apply chunks ([#2281](https://github.com/Artexis10/exomem/issues/2281)) ([eef0fd8](https://github.com/Artexis10/exomem/commit/eef0fd8d6abcb90b7b2eb02ab7669f5324783082))
* **lexstore:** catch up a lag over the foreground cap in capped steps ([#2270](https://github.com/Artexis10/exomem/issues/2270)) ([1786527](https://github.com/Artexis10/exomem/commit/17865277e924d4c8f970acb4e43d41d66a96585f))

## [0.153.1](https://github.com/Artexis10/exomem/compare/v0.153.0...v0.153.1) (2026-10-31)


### Bug Fixes

* **auth:** keep a refresh grant when a slow response makes the client retry ([#2278](https://github.com/Artexis10/exomem/issues/2278)) ([459e487](https://github.com/Artexis10/exomem/commit/459e487822d42861b38ac2d8782a23d3405674ad))
* **collections:** route structured-files maintenance on store collections to the store thread ([#2276](https://github.com/Artexis10/exomem/issues/2276)) ([db59abd](https://github.com/Artexis10/exomem/commit/db59abd471de06826733e8d850399e6e17c21a8f))

## [0.153.0](https://github.com/Artexis10/exomem/compare/v0.152.0...v0.153.0) (2026-10-31)


### Features

* **adoption:** commit own notes in batches, finish honestly and keep inline tags ([#2258](https://github.com/Artexis10/exomem/issues/2258)) ([45cd755](https://github.com/Artexis10/exomem/commit/45cd755adf62128e0a49b511ada6f5785a0e9051))
* **maintenance:** run remote vault maintenance as governed background jobs ([#2233](https://github.com/Artexis10/exomem/issues/2233)) ([b1922cc](https://github.com/Artexis10/exomem/commit/b1922cc76a2d1f49149f430c5a45be5c4edf37c2))
* **media:** bound media store read-back space for imports larger than the volume ([#2262](https://github.com/Artexis10/exomem/issues/2262)) ([4dedb7d](https://github.com/Artexis10/exomem/commit/4dedb7dfe65171f07c0c80c69178d421267b4f97))


### Bug Fixes

* **benchmarks:** resume organisation replay runs after a crash ([#2265](https://github.com/Artexis10/exomem/issues/2265)) ([3ecd865](https://github.com/Artexis10/exomem/commit/3ecd865cc713f74ca8306d7d2e071aab04a14c5c))
* **collections:** do not read a just-published view as an owner edit before its stat is recorded ([#2263](https://github.com/Artexis10/exomem/issues/2263)) ([ffbeac6](https://github.com/Artexis10/exomem/commit/ffbeac68e2b434e8b76a2efe15c98e310663effb))
* **collections:** wait out store-write contention on the request thread ([#2250](https://github.com/Artexis10/exomem/issues/2250)) ([e5a6fde](https://github.com/Artexis10/exomem/commit/e5a6fde0d2f9a18fad6f54207144e4cf7eea9482))
* **lexstore:** publish a full catalogue rebuild under observed writes ([#2253](https://github.com/Artexis10/exomem/issues/2253)) ([b02d8e2](https://github.com/Artexis10/exomem/commit/b02d8e2aca589fc3222fe1f6ef832a5f1d85f27b))
* **lexstore:** reconcile an identity-current catalogue instead of re-parsing the corpus ([#2247](https://github.com/Artexis10/exomem/issues/2247)) ([d5a71de](https://github.com/Artexis10/exomem/commit/d5a71deeaeee9fe68c31645928deda2a96d95224))
* **mcp:** keep one session identity for the life of a stdio connection ([#2252](https://github.com/Artexis10/exomem/issues/2252)) ([026c25f](https://github.com/Artexis10/exomem/commit/026c25fda3214fc2b974c363f95101725a33ed49))
* **media:** contain GPU faults and defer speech on a busy GPU ([#2221](https://github.com/Artexis10/exomem/issues/2221)) ([083e82c](https://github.com/Artexis10/exomem/commit/083e82c8c8aca78b33ae84ddb90408949bf1d152))
* **observability:** journal every caller-visible write refusal and count busy only when a caller sees it ([#2248](https://github.com/Artexis10/exomem/issues/2248)) ([db43ce3](https://github.com/Artexis10/exomem/commit/db43ce3b0c110fd64c67214c8b05dd5e493acc47))
* **service:** open the listeners before the first worker is ready ([#2254](https://github.com/Artexis10/exomem/issues/2254)) ([f0a3037](https://github.com/Artexis10/exomem/commit/f0a3037168c30c32f774929d76676d3541bac7d3))
* tolerate a released owner lock at writer startup; record the writing release in history ([#2240](https://github.com/Artexis10/exomem/issues/2240)) ([d81cfa8](https://github.com/Artexis10/exomem/commit/d81cfa8e19c5c8e20b76be97c48ec145db219e5e))
* **writes:** wait out a short warm-up instead of refusing keyed writes ([#2245](https://github.com/Artexis10/exomem/issues/2245)) ([fa47a61](https://github.com/Artexis10/exomem/commit/fa47a6143dc51f0ce4d23a38a8304df7a2176ed9))
* **writes:** wait out busy boundaries for Studio actions and for waiters in other processes ([#2255](https://github.com/Artexis10/exomem/issues/2255)) ([31e1627](https://github.com/Artexis10/exomem/commit/31e1627b7cc545f14dfb4ecc6b1c1fdfbeb7b520))


### Performance

* **adoption:** cut each import call's fixed cost on a grown vault ([#2266](https://github.com/Artexis10/exomem/issues/2266)) ([af95b14](https://github.com/Artexis10/exomem/commit/af95b145cc61253ea3b9ac29985589d5accf9a85))
* **graph:** prove a created, removed or retitled page's topology by the pages that moved ([#2259](https://github.com/Artexis10/exomem/issues/2259)) ([ade66af](https://github.com/Artexis10/exomem/commit/ade66af8f3016219e0612a0fb57c07f98d45ba24))
* **graph:** prove dependency-index completeness from a stored record and drop unused whole-table counts ([#2267](https://github.com/Artexis10/exomem/issues/2267)) ([74c8160](https://github.com/Artexis10/exomem/commit/74c8160748303ec8421f77e3fe89ed71b988b136))
* **review:** halve the entity-recurrence attention call and time every audit check ([#2244](https://github.com/Artexis10/exomem/issues/2244)) ([0d5110a](https://github.com/Artexis10/exomem/commit/0d5110a682b9034278e16db6deaead4ff42860ec))
* **watcher:** subscribe only to the filesystem events the watcher handles ([#2260](https://github.com/Artexis10/exomem/issues/2260)) ([b22334d](https://github.com/Artexis10/exomem/commit/b22334df4d2c7ae5245d999e47a7332771f2e845))

## [0.152.0](https://github.com/Artexis10/exomem/compare/v0.151.1...v0.152.0) (2026-10-31)


### Features

* **collections:** run structured-files filename maintenance on store collections ([#2218](https://github.com/Artexis10/exomem/issues/2218)) ([655075f](https://github.com/Artexis10/exomem/commit/655075f126f44e660bd783f6d859ae0e3de0755f))
* **import:** file large imports with one copy, paging and agent guidance ([#2205](https://github.com/Artexis10/exomem/issues/2205)) ([3c78ac4](https://github.com/Artexis10/exomem/commit/3c78ac4e72c6c30dafd8a8d55075ec07cb09b1c0))
* **studio:** show relation labels in graph and queue views ([#2235](https://github.com/Artexis10/exomem/issues/2235)) ([eb059b7](https://github.com/Artexis10/exomem/commit/eb059b7134df6bbf31c20205eca8cb060e027004))


### Bug Fixes

* **collections:** keep the store's background work off the lease after an idle release ([#2219](https://github.com/Artexis10/exomem/issues/2219)) ([32b69df](https://github.com/Artexis10/exomem/commit/32b69dfda7afc19395551b2aa9e9e9d331acca0d))
* **ingress:** keep a local grant out of later requests on its connection ([#2239](https://github.com/Artexis10/exomem/issues/2239)) ([aaca427](https://github.com/Artexis10/exomem/commit/aaca42725b9c8f59289d647b89fe48733908e844))
* **readiness:** keep a proven runtime ready while its recall catalogue lags ([#2216](https://github.com/Artexis10/exomem/issues/2216)) ([81f1ab7](https://github.com/Artexis10/exomem/commit/81f1ab7757f5926c4ee7abadaae2cad28256c6ef))
* **recall:** prove lexical custody on every stored eligibility column ([#2222](https://github.com/Artexis10/exomem/issues/2222)) ([821d77b](https://github.com/Artexis10/exomem/commit/821d77bb83a3650f38c70c33f27bdfb6f9a359b4))
* **records:** report a held schema refusal as a refusal, not a committed write ([#2251](https://github.com/Artexis10/exomem/issues/2251)) ([c82170c](https://github.com/Artexis10/exomem/commit/c82170c27a4e4b2d6510a425b12192ae2a6a5a55))
* **service:** keep the listener up and restart a crashed worker in place ([#2231](https://github.com/Artexis10/exomem/issues/2231)) ([a5e579c](https://github.com/Artexis10/exomem/commit/a5e579c9cdfbc4c38a086f601e04ac4cee53995d))
* **writes:** keep the due-state delta from rebuilding the vault resolver under a held boundary ([#2227](https://github.com/Artexis10/exomem/issues/2227)) ([9c18a4f](https://github.com/Artexis10/exomem/commit/9c18a4f1499e871db4457373c244fde610bb7ecb))
* **writes:** keep the self-write echo suppression under derived batch custody ([#2217](https://github.com/Artexis10/exomem/issues/2217)) ([b6eb2fa](https://github.com/Artexis10/exomem/commit/b6eb2faa68958d84acfd2f90d58b55f7099f7708))


### Performance

* **collections:** re-admit an unchanged store without copying its replica ([#2225](https://github.com/Artexis10/exomem/issues/2225)) ([39ecf26](https://github.com/Artexis10/exomem/commit/39ecf26e684453ce61f7a15de40a8c62e6f4e8d6))
* **collections:** size derived row batches to a time budget ([#2226](https://github.com/Artexis10/exomem/issues/2226)) ([1c1c1a2](https://github.com/Artexis10/exomem/commit/1c1c1a277d92a6a2883061395fb1f04a2e0b4608))
* **graph:** keep the drain's work under the boundary proportional to what changed ([#2223](https://github.com/Artexis10/exomem/issues/2223)) ([9da7443](https://github.com/Artexis10/exomem/commit/9da74431ee635b0e71aa536e91eef6fbe200c57a))
* open the resolution scope on collection writes and background drains ([#2214](https://github.com/Artexis10/exomem/issues/2214)) ([28c6560](https://github.com/Artexis10/exomem/commit/28c6560afa17f9479c03d4848c94d4d4b3c84272))
* **relations:** resolve suggestion wikilinks with one vault index per call ([#2229](https://github.com/Artexis10/exomem/issues/2229)) ([039cdc3](https://github.com/Artexis10/exomem/commit/039cdc321914e3c208aa413fe7c58d006cb1b2b4))
* **store:** keep the render-equality proof across page decisions and narrow the tombstone generation ([#2249](https://github.com/Artexis10/exomem/issues/2249)) ([4566d17](https://github.com/Artexis10/exomem/commit/4566d176c90b358ab1c03be8b27d35d69d45959d))

## [0.151.1](https://github.com/Artexis10/exomem/compare/v0.151.0...v0.151.1) (2026-10-30)


### Bug Fixes

* **collections:** refuse an unchanged settlement failure without settling again ([#2211](https://github.com/Artexis10/exomem/issues/2211)) ([b1a34ce](https://github.com/Artexis10/exomem/commit/b1a34cef65de01f23b6d7ca6095105e22080491a))
* **service:** answer a call whose worker died as retryable ([#2213](https://github.com/Artexis10/exomem/issues/2213)) ([bd1f797](https://github.com/Artexis10/exomem/commit/bd1f797a2ba20a80c20cd2fdc264fa4e4b2c251a))
* **writes:** wait out ordinary boundary contention for every keyed write ([#2209](https://github.com/Artexis10/exomem/issues/2209)) ([f4101b2](https://github.com/Artexis10/exomem/commit/f4101b23e73ca8b9ced99c20e7242c9004de4b5c))


### Performance

* **ci:** seed both MCP latency arms at once ([#2215](https://github.com/Artexis10/exomem/issues/2215)) ([ff6cfa9](https://github.com/Artexis10/exomem/commit/ff6cfa958227ecb15df795bfa293c223e30cbe10))

## [0.151.0](https://github.com/Artexis10/exomem/compare/v0.150.0...v0.151.0) (2026-10-30)


### Features

* retain media allowance custody through Trash ([#2192](https://github.com/Artexis10/exomem/issues/2192)) ([351cfc4](https://github.com/Artexis10/exomem/commit/351cfc4c7f5fd456aac9d519b81eacdd5bb682d8))


### Performance

* **activation:** decide the owner's store-owned carry pages in one store request ([#2210](https://github.com/Artexis10/exomem/issues/2210)) ([decab53](https://github.com/Artexis10/exomem/commit/decab5367a38d844b3a7e9f3331a0d6f418130dd))

## [0.150.0](https://github.com/Artexis10/exomem/compare/v0.149.0...v0.150.0) (2026-10-30)


### Features

* **cloud:** add encrypted media storage and signed-in file transfer ([#2140](https://github.com/Artexis10/exomem/issues/2140)) ([363c947](https://github.com/Artexis10/exomem/commit/363c947fbe32a74782dcdf342686887642f34d2e))
* **media:** speech language hints, batched GPU decoding, recorded ASR decisions and explicit reprocess ([#2202](https://github.com/Artexis10/exomem/issues/2202)) ([cfcadb6](https://github.com/Artexis10/exomem/commit/cfcadb655d91ae8245ab8668797f344067d0fc15))


### Bug Fixes

* **contract:** explain refusals that block a retype across folders ([#2204](https://github.com/Artexis10/exomem/issues/2204)) ([1d12e1f](https://github.com/Artexis10/exomem/commit/1d12e1f001dbb2da38a0dbc1f01be189e45da4e5))
* **curation:** let remote clients run the governed curation workflow ([#2198](https://github.com/Artexis10/exomem/issues/2198)) ([ec22fae](https://github.com/Artexis10/exomem/commit/ec22fae3793675004a96455c32ff4a225a5973f8))
* preserve media custody and resume source uploads ([#2188](https://github.com/Artexis10/exomem/issues/2188)) ([1a3dee1](https://github.com/Artexis10/exomem/commit/1a3dee1522a3bac3900ab13eb10d16088f5bec90))
* **recall:** retire pending custody for pages a lane never indexes ([#2203](https://github.com/Artexis10/exomem/issues/2203)) ([6df27ff](https://github.com/Artexis10/exomem/commit/6df27ff4e57f871f9a7e6c7c26226c4e36ff6992))
* **refs:** let ordinary writes go through while indexing catches up ([#2199](https://github.com/Artexis10/exomem/issues/2199)) ([0b8fd1f](https://github.com/Artexis10/exomem/commit/0b8fd1f870a359bca0eda0243b8795caab51b3c1))
* **vault:** hash a binary where its bytes change hands, not at every check ([#2201](https://github.com/Artexis10/exomem/issues/2201)) ([c3768f5](https://github.com/Artexis10/exomem/commit/c3768f5b96e8a9d4cba73ee74eaf61d089e33269))


### Performance

* **activation:** bound maps activation latency and settle the packet budget ([#2206](https://github.com/Artexis10/exomem/issues/2206)) ([066baec](https://github.com/Artexis10/exomem/commit/066baec972f1929e875fb847a8df395f33bfeac7))

## [0.149.0](https://github.com/Artexis10/exomem/compare/v0.148.0...v0.149.0) (2026-10-29)


### Features

* **activation:** add a turn slice to the maps packet, on by default ([#2160](https://github.com/Artexis10/exomem/issues/2160)) ([544adbc](https://github.com/Artexis10/exomem/commit/544adbc1e3940b3aa86260b6ff55cf52a0d166f6))
* complete the typed memory tool catalogue ([#2139](https://github.com/Artexis10/exomem/issues/2139)) ([a5091aa](https://github.com/Artexis10/exomem/commit/a5091aa8dfddce4317433c7dd4977b4423d7dcb2))


### Bug Fixes

* **derived:** settle expired advisories, log refusals, and keep the drain moving ([#2177](https://github.com/Artexis10/exomem/issues/2177)) ([df7f4cf](https://github.com/Artexis10/exomem/commit/df7f4cf2aa5d6b74d6e7715f9c1f0630951ffcab))
* **links:** retain original owners during resolution ([#2197](https://github.com/Artexis10/exomem/issues/2197)) ([03527df](https://github.com/Artexis10/exomem/commit/03527df8418238a000b3db65bb8490979526e67d))
* **logging:** quiet routine lock and lease events at INFO ([#2176](https://github.com/Artexis10/exomem/issues/2176)) ([71a4ddf](https://github.com/Artexis10/exomem/commit/71a4ddfda09edd7d4adf40a8142e28d2abaea42d))
* **media:** keep speech after an early window end; keep prepacking where weights are not shared ([#2173](https://github.com/Artexis10/exomem/issues/2173)) ([3e0509f](https://github.com/Artexis10/exomem/commit/3e0509f074576feab8ba69e9270b76cd726539cc))
* **media:** preserve string types in evidence tags ([#2195](https://github.com/Artexis10/exomem/issues/2195)) ([258f9f3](https://github.com/Artexis10/exomem/commit/258f9f3c01060c4856a517767f36a5113a4cb56e))
* **media:** start ingestion before optional graph recovery ([#2189](https://github.com/Artexis10/exomem/issues/2189)) ([dc1970f](https://github.com/Artexis10/exomem/commit/dc1970fc2ae8c14e8e641f0e20539fa071604191))
* **recall:** keep catalogue coverage relative to the reader ([#2179](https://github.com/Artexis10/exomem/issues/2179)) ([82d714e](https://github.com/Artexis10/exomem/commit/82d714e9917cbc4ace04c1ad03aa189a07721877))
* **release:** run full CI on ready PRs and qualify Python independently ([#2125](https://github.com/Artexis10/exomem/issues/2125)) ([143af29](https://github.com/Artexis10/exomem/commit/143af29374314860076727af25469d579f9a4535))
* restore governed references and reliable release verification ([#2193](https://github.com/Artexis10/exomem/issues/2193)) ([fb0872d](https://github.com/Artexis10/exomem/commit/fb0872dba15925dff660001077d09ce2d4ee2a8c))
* **sources:** retain classification history across reversals ([#2190](https://github.com/Artexis10/exomem/issues/2190)) ([f23ba50](https://github.com/Artexis10/exomem/commit/f23ba50d63c30393065d2db0dae94f8da5a8f50c))
* **storage:** harden local reservation follow-ups ([#2185](https://github.com/Artexis10/exomem/issues/2185)) ([1a434bd](https://github.com/Artexis10/exomem/commit/1a434bdac930501a561b039df14939b4d4e2dcdf))
* **store:** back off rebuilds while derived sources remain missing ([#2183](https://github.com/Artexis10/exomem/issues/2183)) ([808f6ea](https://github.com/Artexis10/exomem/commit/808f6ea5068e27bfe64765a602b3a0a7c686707e))
* **store:** retry queries after an idle handle handoff ([#2187](https://github.com/Artexis10/exomem/issues/2187)) ([c7295ec](https://github.com/Artexis10/exomem/commit/c7295ec6e08ce92178f39fbcf4220aec97550856))


### Performance

* **recall:** reuse admitted word counts for exact top-k ranking ([#2186](https://github.com/Artexis10/exomem/issues/2186)) ([0ff0441](https://github.com/Artexis10/exomem/commit/0ff04415863709a169132c6c66a25b0c3b75270b))
* **records:** reuse authorization within collection inventories ([#2181](https://github.com/Artexis10/exomem/issues/2181)) ([d4aacfe](https://github.com/Artexis10/exomem/commit/d4aacfedc7c369ee06a7d6f319b6ad64614d64b9))

## [0.148.0](https://github.com/Artexis10/exomem/compare/v0.147.0...v0.148.0) (2026-10-27)


### Features

* **cloud:** reserve local growth and online backups in the provider ([#2145](https://github.com/Artexis10/exomem/issues/2145)) ([808543b](https://github.com/Artexis10/exomem/commit/808543bb5c6385f3ed43c689294f2b2122e9671b))
* **collections:** ordered derived item keys, open-member revert and wider import time bases ([#2166](https://github.com/Artexis10/exomem/issues/2166)) ([2ce15ac](https://github.com/Artexis10/exomem/commit/2ce15acfddb48f6e8d18b6b18f4cf7c2c1b89f6b))
* **maps:** let the agent declare topics on project keys, folders and tags ([#2164](https://github.com/Artexis10/exomem/issues/2164)) ([a0d4a26](https://github.com/Artexis10/exomem/commit/a0d4a2636cdb2aabdb2535f64000032cc049fb16))
* **media:** ship offline speech, image vectors and multilingual image queries ([#2142](https://github.com/Artexis10/exomem/issues/2142)) ([aa37605](https://github.com/Artexis10/exomem/commit/aa37605237711d8005de3d8a7dedf06d2382d4b2))


### Bug Fixes

* **bench:** show the judge the same source text for both arms ([#2155](https://github.com/Artexis10/exomem/issues/2155)) ([970aace](https://github.com/Artexis10/exomem/commit/970aace97b0861774d5585a390efad2262999fd1))
* **collections:** republish a replica that an earlier schema published ([#2175](https://github.com/Artexis10/exomem/issues/2175)) ([7c87d57](https://github.com/Artexis10/exomem/commit/7c87d57f1afa425569ba1e8b3b704f019bb1ca29))
* **governance:** strip the source trail from context packs under a bridge release ([#2157](https://github.com/Artexis10/exomem/issues/2157)) ([50dcef8](https://github.com/Artexis10/exomem/commit/50dcef8e07c6a82bcaa4ad60e4d238e792288db2))
* **graph:** let background callers stop at queued instead of rebuilding the vault ([#2150](https://github.com/Artexis10/exomem/issues/2150)) ([11e431c](https://github.com/Artexis10/exomem/commit/11e431c837625be7a09122485a385a7d59e46b04))
* **relations:** keep untouched registry entries as saved on a delta save ([#2169](https://github.com/Artexis10/exomem/issues/2169)) ([2f55460](https://github.com/Artexis10/exomem/commit/2f554608157a211c1d6de8e61cb574c06e69e22f))
* remove unused managed release directories after a verified upgrade ([#2171](https://github.com/Artexis10/exomem/issues/2171)) ([050f0d3](https://github.com/Artexis10/exomem/commit/050f0d31ec438a55a1a50e0cb9d3a84cdcb067bb))
* **semantic:** name the calling operation's validate form in disposition refusals ([#2172](https://github.com/Artexis10/exomem/issues/2172)) ([ca1b5c4](https://github.com/Artexis10/exomem/commit/ca1b5c41f17aed0fad4c8bb8f14b244ab2f32180))


### Performance

* **collections:** skip store-owned views before building paths in the records inventory ([#2170](https://github.com/Artexis10/exomem/issues/2170)) ([8c5f918](https://github.com/Artexis10/exomem/commit/8c5f91876966417c980f4c56b7093b97494a730a))
* keep store reads from waiting behind maintenance ticks ([#2153](https://github.com/Artexis10/exomem/issues/2153)) ([db3ce86](https://github.com/Artexis10/exomem/commit/db3ce86efee0ad798a14a529d554d6004532b833))
* **records:** project record links from the published corpus, not a per-query vault walk ([#2159](https://github.com/Artexis10/exomem/issues/2159)) ([ececce3](https://github.com/Artexis10/exomem/commit/ececce3df200b87f5a904c7666644751ec06e0ee))

## [0.147.0](https://github.com/Artexis10/exomem/compare/v0.146.1...v0.147.0) (2026-10-27)


### Features

* **activation:** serve context maps by default ([#2152](https://github.com/Artexis10/exomem/issues/2152)) ([9ecd139](https://github.com/Artexis10/exomem/commit/9ecd1391cb7bb0cafd027e363c19639cda8101ea))
* add shared note homes and reversible promotions ([#2122](https://github.com/Artexis10/exomem/issues/2122)) ([ae04ef7](https://github.com/Artexis10/exomem/commit/ae04ef7716b62508885562490e9f334069dc3bca))
* **bench:** compare Cloud and local recall over the same MCP wire ([#2148](https://github.com/Artexis10/exomem/issues/2148)) ([059bd6b](https://github.com/Artexis10/exomem/commit/059bd6be2bc2237eda10e24f47d7e1699c400149))
* capture original files through session upload handoffs ([#2132](https://github.com/Artexis10/exomem/issues/2132)) ([c333eb4](https://github.com/Artexis10/exomem/commit/c333eb423f1daa96508f6ca45414c7b88470542c))
* **cloud:** accept gateway upload handoffs on selected cells ([#2144](https://github.com/Artexis10/exomem/issues/2144)) ([669e969](https://github.com/Artexis10/exomem/commit/669e9691a42a5992f53845fa434bae3d5e0f49fb))
* **cloud:** isolate cell keys and protect content scratch ([#2126](https://github.com/Artexis10/exomem/issues/2126)) ([4acf160](https://github.com/Artexis10/exomem/commit/4acf160e4efa381d17eb9c1c9f5f7cb35450ca6a))
* **cloud:** publish import limits and wait for safe storage growth ([#2121](https://github.com/Artexis10/exomem/issues/2121)) ([dd74a41](https://github.com/Artexis10/exomem/commit/dd74a41cdd92b149c85d961faa7499cd4501c000))
* **search:** carry a bounded excerpt on compact page hits ([#2149](https://github.com/Artexis10/exomem/issues/2149)) ([4b2d4ec](https://github.com/Artexis10/exomem/commit/4b2d4ec55e9c9b72cf3680b9096f07732b0b2629))


### Bug Fixes

* **benchmarks:** stop prepared servers before copying evidence ([#2138](https://github.com/Artexis10/exomem/issues/2138)) ([0928a13](https://github.com/Artexis10/exomem/commit/0928a13bca515128c7f4a28f43f6248e96f69aa5))
* **capture:** tolerate legacy pages during identity lookup ([#2127](https://github.com/Artexis10/exomem/issues/2127)) ([be0f9cc](https://github.com/Artexis10/exomem/commit/be0f9cc9e73dbfe27033717560299fa989ba5fcd))
* **ci:** stop the MCP read latency gate from failing full runs until it fits its budget ([#2158](https://github.com/Artexis10/exomem/issues/2158)) ([6497c63](https://github.com/Artexis10/exomem/commit/6497c63d1a163945226a799541b10a07be563df5))
* defer derived work during bulk imports ([#2124](https://github.com/Artexis10/exomem/issues/2124)) ([8aa0a40](https://github.com/Artexis10/exomem/commit/8aa0a40e0d419f5b2b2570685b0cf0e711a20bed))
* guide full-source compilation and relation review ([#2136](https://github.com/Artexis10/exomem/issues/2136)) ([1c28844](https://github.com/Artexis10/exomem/commit/1c288447861562872d7bbba65557b02b6e262070))
* hand migrated file custody to the SQL owner ([#2135](https://github.com/Artexis10/exomem/issues/2135)) ([0934d61](https://github.com/Artexis10/exomem/commit/0934d617bba84e19fc5aa9289fd0618789d4d57c))
* preserve canonical query sources without rendering views ([#2143](https://github.com/Artexis10/exomem/issues/2143)) ([0a2fcad](https://github.com/Artexis10/exomem/commit/0a2fcad3831f499cf75c41d6fb1da877abb1ffe5))
* restore Python 3.11 homes imports ([#2133](https://github.com/Artexis10/exomem/issues/2133)) ([93e9722](https://github.com/Artexis10/exomem/commit/93e9722882ca8c75f1c60745bd8f7a32d35d437c))
* **sensing:** bound status details and guard projection rebuilds ([#2128](https://github.com/Artexis10/exomem/issues/2128)) ([3f794e3](https://github.com/Artexis10/exomem/commit/3f794e35bc137050b007039b8a009dcf5ff91915))
* **store:** keep a restored store unadmitted while its cutover replaces it ([#2146](https://github.com/Artexis10/exomem/issues/2146)) ([0571d3d](https://github.com/Artexis10/exomem/commit/0571d3d0533f314a58dc04892569088dab35e7bf))
* **store:** refresh stale query history before MCP release ([#2130](https://github.com/Artexis10/exomem/issues/2130)) ([a9a33cb](https://github.com/Artexis10/exomem/commit/a9a33cbaa7b930deff1c6ad93f009ef708e0a8da))


### Performance

* cut Records and Planning read, query and list latency at the MCP boundary ([#2151](https://github.com/Artexis10/exomem/issues/2151)) ([c77aa58](https://github.com/Artexis10/exomem/commit/c77aa584acdb507061b41408758906155343be6d))
* **recall:** add paired latency measurement and request CPU accounting ([#2101](https://github.com/Artexis10/exomem/issues/2101)) ([c2eba4c](https://github.com/Artexis10/exomem/commit/c2eba4c38c0ee137e435a1f4ec53366e906a9b63))
* **recall:** reuse published release verdicts for unit ranking ([#2129](https://github.com/Artexis10/exomem/issues/2129)) ([fd5f01a](https://github.com/Artexis10/exomem/commit/fd5f01a13d5ad70825e8de4aa4e38a6cae28e808))
* skip store item views in the Records legacy tracker sweep ([#2147](https://github.com/Artexis10/exomem/issues/2147)) ([fe57078](https://github.com/Artexis10/exomem/commit/fe5707848a8869c5b0aa4c2bc66cb1ce53a04d13))

## [0.146.1](https://github.com/Artexis10/exomem/compare/v0.146.0...v0.146.1) (2026-10-26)


### Bug Fixes

* centralize pending-write retry guidance ([#2118](https://github.com/Artexis10/exomem/issues/2118)) ([4b019c3](https://github.com/Artexis10/exomem/commit/4b019c366a9bc9fe36fd9363928e0bccaed97433))

## [0.146.0](https://github.com/Artexis10/exomem/compare/v0.145.1...v0.146.0) (2026-10-26)


### Features

* **import:** adopt own notes as drafts and serve the Source backlog to agents ([#2114](https://github.com/Artexis10/exomem/issues/2114)) ([d63b496](https://github.com/Artexis10/exomem/commit/d63b496c11df80edfd0433e39aae0537331886db))


### Bug Fixes

* **collection-store:** bound reads, wait out handoffs, name lock holders, release at stop, refresh legacy audit ([#2115](https://github.com/Artexis10/exomem/issues/2115)) ([d703e30](https://github.com/Artexis10/exomem/commit/d703e30e34dfbba379deab1f20e9b2d29a9ab204))

## [0.145.1](https://github.com/Artexis10/exomem/compare/v0.145.0...v0.145.1) (2026-10-26)


### Bug Fixes

* **graph:** key file rows by exact path and replay stale watcher batches ([#2112](https://github.com/Artexis10/exomem/issues/2112)) ([0de47b1](https://github.com/Artexis10/exomem/commit/0de47b1f6fe7033aa6953bb6b6ef56fd9f84a5ba))

## [0.145.0](https://github.com/Artexis10/exomem/compare/v0.144.4...v0.145.0) (2026-10-26)


### Features

* **import:** stage outside folders and report Cloud import phases ([#2110](https://github.com/Artexis10/exomem/issues/2110)) ([69e8812](https://github.com/Artexis10/exomem/commit/69e88121a94ec700ea426287ba75404f3b22f1a9))

## [0.144.4](https://github.com/Artexis10/exomem/compare/v0.144.3...v0.144.4) (2026-10-25)


### Bug Fixes

* bound relationship lookup and retry lexical contention ([#2109](https://github.com/Artexis10/exomem/issues/2109)) ([3d9ed53](https://github.com/Artexis10/exomem/commit/3d9ed5343b7bc53d13a6479299f53ea5c7b23271))
* **recall:** prove finite mixed result completeness ([#2107](https://github.com/Artexis10/exomem/issues/2107)) ([22cf9c5](https://github.com/Artexis10/exomem/commit/22cf9c5c83f551eb60db2dae44edb0e8f295d1c8))

## [0.144.3](https://github.com/Artexis10/exomem/compare/v0.144.2...v0.144.3) (2026-10-25)


### Bug Fixes

* **governance:** scrub encoded credentials from URI text ([#2105](https://github.com/Artexis10/exomem/issues/2105)) ([068c197](https://github.com/Artexis10/exomem/commit/068c197075286db7c296db53b56bc8cd6c8aeabe))

## [0.144.2](https://github.com/Artexis10/exomem/compare/v0.144.1...v0.144.2) (2026-10-25)


### Bug Fixes

* **leases:** drain shared authority guards before collection close ([#2103](https://github.com/Artexis10/exomem/issues/2103)) ([4c23665](https://github.com/Artexis10/exomem/commit/4c2366563bf90e4c77e2f257e810c29e9b748923))

## [0.144.1](https://github.com/Artexis10/exomem/compare/v0.144.0...v0.144.1) (2026-10-25)


### Bug Fixes

* **collections:** bound ownership and registry admission to relevant paths ([#2099](https://github.com/Artexis10/exomem/issues/2099)) ([7d805ff](https://github.com/Artexis10/exomem/commit/7d805ff23c5a8064a571f0c94bc1ba3bcbb6f21a))
* **lexical:** keep targeted repair when a source moves during a bounded upsert ([#2097](https://github.com/Artexis10/exomem/issues/2097)) ([34de769](https://github.com/Artexis10/exomem/commit/34de7698eabb6617ac619127a5ef185febc7f163))
* retain shared grants during local writer commands ([#2100](https://github.com/Artexis10/exomem/issues/2100)) ([fbb7863](https://github.com/Artexis10/exomem/commit/fbb78638a257f25415591a28ebc1933ebb190c11))


### Performance

* **recall:** reuse catalogue selections across activation phases ([#2094](https://github.com/Artexis10/exomem/issues/2094)) ([205cc54](https://github.com/Artexis10/exomem/commit/205cc5460780872d0dfc70866507a8f367646854))

## [0.144.0](https://github.com/Artexis10/exomem/compare/v0.143.2...v0.144.0) (2026-10-25)


### Features

* **adoption:** preserve collection files and resume imports ([#2081](https://github.com/Artexis10/exomem/issues/2081)) ([9cc52a3](https://github.com/Artexis10/exomem/commit/9cc52a34e9601d791e6d3e9662ea660eee3212bd))

## [0.143.2](https://github.com/Artexis10/exomem/compare/v0.143.1...v0.143.2) (2026-10-25)


### Bug Fixes

* **recall:** reuse catalogue paths and bound graph membership work ([#2091](https://github.com/Artexis10/exomem/issues/2091)) ([b0d5aec](https://github.com/Artexis10/exomem/commit/b0d5aecb61e9aa0ec0fca9fd129e91907b30f526))

## [0.143.1](https://github.com/Artexis10/exomem/compare/v0.143.0...v0.143.1) (2026-10-25)


### Bug Fixes

* **recall:** keep withheld-page proofs within each request ([#2089](https://github.com/Artexis10/exomem/issues/2089)) ([d0711d1](https://github.com/Artexis10/exomem/commit/d0711d1614535fde1b3fdf9c9475f6d9c3808a1f))

## [0.143.0](https://github.com/Artexis10/exomem/compare/v0.142.0...v0.143.0) (2026-10-25)


### Features

* **mcp:** expose Records and Planning as single-purpose read and change tools ([#2082](https://github.com/Artexis10/exomem/issues/2082)) ([fb3a394](https://github.com/Artexis10/exomem/commit/fb3a394bb145f193fe8e3918c78b54c53f356c7c))


### Bug Fixes

* **activation:** read one lexical checkpoint per request and prove deleted withheld pages ([#2083](https://github.com/Artexis10/exomem/issues/2083)) ([3a3d282](https://github.com/Artexis10/exomem/commit/3a3d28291043a191e605f3939b01ccbeed463de7))
* **activation:** report a lag on a fault and pin the remaining readers to the reader checkpoint ([#2087](https://github.com/Artexis10/exomem/issues/2087)) ([250c5ca](https://github.com/Artexis10/exomem/commit/250c5cace2d5dedf056b566d09767c5259776bfe))
* **activation:** report lexical and map coverage relative to the caller's view ([#2079](https://github.com/Artexis10/exomem/issues/2079)) ([356483f](https://github.com/Artexis10/exomem/commit/356483f71eb8f0da87ab61ab6bfae53d7eef4e0c))
* **membench:** serve the switch eval from fresh, warm state ([#2085](https://github.com/Artexis10/exomem/issues/2085)) ([aac18ae](https://github.com/Artexis10/exomem/commit/aac18aed35a2e6fec77c933f295ee923337ba45d))
* name the refusing check and keep errno in Cloud export diagnostics ([#2075](https://github.com/Artexis10/exomem/issues/2075)) ([1e75e7d](https://github.com/Artexis10/exomem/commit/1e75e7de60b6e0e989a3218cd98e70673b7f2f99))
* report a wrong import key as undecryptable however slowly age exits ([#2077](https://github.com/Artexis10/exomem/issues/2077)) ([83c50b8](https://github.com/Artexis10/exomem/commit/83c50b891329d4d18904ecfb74ebe75e3a46a404))


### Performance

* **recall:** publish admitted page verdicts for structured filters and the activation carry ([#2076](https://github.com/Artexis10/exomem/issues/2076)) ([abda7bb](https://github.com/Artexis10/exomem/commit/abda7bb1e3f6a6a5d7dd3301bb6b145ebc9b1227))

## [0.142.0](https://github.com/Artexis10/exomem/compare/v0.141.0...v0.142.0) (2026-10-24)


### Features

* **cloud:** serve import and export control as Cloud MCP tools ([#2059](https://github.com/Artexis10/exomem/issues/2059)) ([c55bb5d](https://github.com/Artexis10/exomem/commit/c55bb5dbdf8da030058d6d607aec4eb2eba63101))
* learn from context misses and keep frontmatter list appends valid ([#2066](https://github.com/Artexis10/exomem/issues/2066)) ([050f749](https://github.com/Artexis10/exomem/commit/050f7495c566e06fc3760f2ca12c5187f1e20339))


### Bug Fixes

* **collection-store:** keep file writers admitted on a legacy replica ([#2065](https://github.com/Artexis10/exomem/issues/2065)) ([ad85443](https://github.com/Artexis10/exomem/commit/ad85443278f6ee06a6cb1288ad13046cf172f2df))
* **curation:** prepare a proposal outside the vault boundary and recheck bindings at the seal ([#2064](https://github.com/Artexis10/exomem/issues/2064)) ([932b94e](https://github.com/Artexis10/exomem/commit/932b94e43c6d54a269cc5e13c54c2097216e6a02))
* **due:** scope a batch's silence to its own invocation ([#2073](https://github.com/Artexis10/exomem/issues/2073)) ([83b53ff](https://github.com/Artexis10/exomem/commit/83b53ff210d67466a391729495460d377eb6897c))
* **history:** report stale name lookup and schedule its refresh ([#2061](https://github.com/Artexis10/exomem/issues/2061)) ([47cb406](https://github.com/Artexis10/exomem/commit/47cb406c1dccd38ca6322b4a63a4eb26e17864e1))
* **origin:** schedule the lookup build on a stale name refusal and answer writers with a retryable code ([#2069](https://github.com/Artexis10/exomem/issues/2069)) ([fa545fe](https://github.com/Artexis10/exomem/commit/fa545fea798e2b4e5679b95097a581fe81262f65))
* preserve checkpoint recovery and index audit boundaries ([#2048](https://github.com/Artexis10/exomem/issues/2048)) ([0ee6234](https://github.com/Artexis10/exomem/commit/0ee6234917b9f68b88b10f7a0b583b1c053384e2))
* **relations:** keep authored entity edges visible and teach specific relations ([#2062](https://github.com/Artexis10/exomem/issues/2062)) ([c331e47](https://github.com/Artexis10/exomem/commit/c331e47c4ee2bd59fd3424010be287f295d6cbc3))
* **writer-lease:** answer a narrowed command's lost grant as fenced ([#2072](https://github.com/Artexis10/exomem/issues/2072)) ([f59917d](https://github.com/Artexis10/exomem/commit/f59917d741aff2d3701612a7782bfa81b29bb89d))
* **writer-lease:** renew a standalone grant with the store capability it acquired with ([#2070](https://github.com/Artexis10/exomem/issues/2070)) ([28b2fd3](https://github.com/Artexis10/exomem/commit/28b2fd31d328e68657d0202f14e7827924d7841d))


### Performance

* **recall:** keep vault-sized work off read requests ([#2068](https://github.com/Artexis10/exomem/issues/2068)) ([21985c2](https://github.com/Artexis10/exomem/commit/21985c24a3afe157e2b5acf7509c9298d1ecdfae))

## [0.141.0](https://github.com/Artexis10/exomem/compare/v0.140.0...v0.141.0) (2026-10-24)


### Features

* **connect:** author typed relations when creating an entity ([#2058](https://github.com/Artexis10/exomem/issues/2058)) ([fd3dea0](https://github.com/Artexis10/exomem/commit/fd3dea0ec86cfa7369642e012f9f495b82c502e6))


### Bug Fixes

* retain content-free Cloud export failure reasons ([#2055](https://github.com/Artexis10/exomem/issues/2055)) ([6bbc9b1](https://github.com/Artexis10/exomem/commit/6bbc9b1ff5a460d58a1d6fc0dea26ff01f3e9d18))

## [0.140.0](https://github.com/Artexis10/exomem/compare/v0.139.0...v0.140.0) (2026-10-24)


### Features

* **collection-store:** enable SQLite collection migrations ([714568d](https://github.com/Artexis10/exomem/commit/714568d8d3ef1ebeef7300d979c8356b9197ede3))


### Bug Fixes

* retain safe canary connection failure details ([12be2c2](https://github.com/Artexis10/exomem/commit/12be2c2dec1a76c4652133116c18d595479aeffd))

## [0.139.0](https://github.com/Artexis10/exomem/compare/v0.138.0...v0.139.0) (2026-10-24)


### Features

* preserve durable text capture identity ([#2041](https://github.com/Artexis10/exomem/issues/2041)) ([dede284](https://github.com/Artexis10/exomem/commit/dede284852de4f742a176d83880533f299347de8))


### Bug Fixes

* renew standalone writer grants during mutations ([#2047](https://github.com/Artexis10/exomem/issues/2047)) ([37ec332](https://github.com/Artexis10/exomem/commit/37ec332cd2de17a34a2733057778c045bab48a8a))
* **startup:** keep watcher seeding outside catalogue publication waits ([#2043](https://github.com/Artexis10/exomem/issues/2043)) ([3dc33fe](https://github.com/Artexis10/exomem/commit/3dc33fe865d767325795e9d29a9ae1b886ac275b))

## [0.138.0](https://github.com/Artexis10/exomem/compare/v0.137.0...v0.138.0) (2026-10-24)


### Features

* **bench:** seed evaluation rounds from retained state ([#2034](https://github.com/Artexis10/exomem/issues/2034)) ([775861b](https://github.com/Artexis10/exomem/commit/775861bb5beaf28ccef8b6aa10eae98ce137a2d6))


### Bug Fixes

* **ci:** retain successful journey recovery diagnostics ([#2039](https://github.com/Artexis10/exomem/issues/2039)) ([b9b423e](https://github.com/Artexis10/exomem/commit/b9b423e129329d624e7b1c75a5d6766bcf2fc292))
* explain stable identity recovery for legacy edits ([#2038](https://github.com/Artexis10/exomem/issues/2038)) ([c465fab](https://github.com/Artexis10/exomem/commit/c465fab896058788ef4d102a33d90e6daca71117))


### Performance

* **recall:** hydrate only the frozen mixed recall selection ([2fb6bd8](https://github.com/Artexis10/exomem/commit/2fb6bd805d0a6790a5579aac98c57f5503e7fb89))

## [0.137.0](https://github.com/Artexis10/exomem/compare/v0.136.0...v0.137.0) (2026-10-24)


### Features

* clarify memory tool names, activity titles and operation guidance ([2ade710](https://github.com/Artexis10/exomem/commit/2ade710da857c8f4e48ebe9a419ff0715dfaa96f))


### Bug Fixes

* choose coherent capture homes and reuse curation preparation ([#2030](https://github.com/Artexis10/exomem/issues/2030)) ([af17387](https://github.com/Artexis10/exomem/commit/af173872f45e2303784797c3d630fcc23c31cc2e))
* **ci:** select the requested runtime and bound query recovery ([#2035](https://github.com/Artexis10/exomem/issues/2035)) ([41399e9](https://github.com/Artexis10/exomem/commit/41399e92533d8598eee4cc01467bc4455ea61140))
* freeze mixed recall before page hydration ([#2026](https://github.com/Artexis10/exomem/issues/2026)) ([1ee9b6b](https://github.com/Artexis10/exomem/commit/1ee9b6b097ec1cf42734c7917835adb87bc2371b))
* **graph:** yield availability sealing to queued writers ([#2023](https://github.com/Artexis10/exomem/issues/2023)) ([eabd3a7](https://github.com/Artexis10/exomem/commit/eabd3a75af318be75c435adb06df45fabb167690))
* include citation guidance in native activation ([#2022](https://github.com/Artexis10/exomem/issues/2022)) ([7854f79](https://github.com/Artexis10/exomem/commit/7854f79a4de13824a7de71e5fd97a7df138251d1))
* **query:** preserve issued cursors across terminal egress ([#2028](https://github.com/Artexis10/exomem/issues/2028)) ([f78adf1](https://github.com/Artexis10/exomem/commit/f78adf18c015ae6417f42af31da8de62714dbb40))

## [0.136.0](https://github.com/Artexis10/exomem/compare/v0.135.0...v0.136.0) (2026-10-23)


### Features

* **bench:** add the maps-versus-anchors switch evaluation harness ([#1999](https://github.com/Artexis10/exomem/issues/1999)) ([f1586e0](https://github.com/Artexis10/exomem/commit/f1586e00360f1707984de6ccf8824d63b19fecca))


### Bug Fixes

* **bench:** add a build-only CPU budget and recover arm retries in the switch evaluation ([#2019](https://github.com/Artexis10/exomem/issues/2019)) ([eb0a771](https://github.com/Artexis10/exomem/commit/eb0a771e46c483a68fad9a756301e91322d88a7f))
* **recall:** drive keyword groups from trigram matches ([#2029](https://github.com/Artexis10/exomem/issues/2029)) ([0df8017](https://github.com/Artexis10/exomem/commit/0df80179e588afb94ac2e11e5675d06945d04ae3))
* reserve temporary storage for owner exports ([5c2b10a](https://github.com/Artexis10/exomem/commit/5c2b10ae061f7499c507850c53481fb8b4b73321))
* stop two release-gate flakes (watcher self-write, re-seed lexical repair) ([#2016](https://github.com/Artexis10/exomem/issues/2016)) ([10bc16c](https://github.com/Artexis10/exomem/commit/10bc16cd84013e0fad7eb62ee362e03d3a76e59a))


### Performance

* **indexes:** skip discarded Source index rendering ([#2001](https://github.com/Artexis10/exomem/issues/2001)) ([ae9e740](https://github.com/Artexis10/exomem/commit/ae9e740d0a8a378763c42f5808cf896e85ecbb5b))
* **recall:** attribute matrix catch-up preparation and copying ([#2002](https://github.com/Artexis10/exomem/issues/2002)) ([be57bc6](https://github.com/Artexis10/exomem/commit/be57bc686a6500c45237a91a61e88763a3ed5c31))
* **recall:** bound keyword hydration by emitted groups ([#2009](https://github.com/Artexis10/exomem/issues/2009)) ([d1f3d6a](https://github.com/Artexis10/exomem/commit/d1f3d6a3ce30c748d04d7a4c4647fe19af08dd7b))
* **recall:** reuse unit reads and hydrate selected dense evidence ([#2000](https://github.com/Artexis10/exomem/issues/2000)) ([5e71442](https://github.com/Artexis10/exomem/commit/5e71442ec3267145a9a061cfac35e4aa4a2ca5f7))

## [0.135.0](https://github.com/Artexis10/exomem/compare/v0.134.5...v0.135.0) (2026-10-23)


### Features

* **context:** build the context catalogue, derived views and the maps activation packet ([#1995](https://github.com/Artexis10/exomem/issues/1995)) ([f179a89](https://github.com/Artexis10/exomem/commit/f179a8913f50e62f1d2a9c182c957986fd89af6b))


### Bug Fixes

* **collection-store:** retry unstarted replica publication ([#2006](https://github.com/Artexis10/exomem/issues/2006)) ([1e3977b](https://github.com/Artexis10/exomem/commit/1e3977b3243676b25ecbba3d38648c7be8e8acad))
* **hooks:** handle concurrent checkpoint directory creation ([#2014](https://github.com/Artexis10/exomem/issues/2014)) ([54020b3](https://github.com/Artexis10/exomem/commit/54020b38ac4bdfa187df514e82cc8a89a42646c3))

### Rollback compatibility

After this release writes a derived receipt, rollback to 0.134.x needs a compatible receipt reader.
An empty queue alone is insufficient: an older release can reject a replay of a retained catalogue receipt.
A compatible rollback artifact is not yet qualified.

## [0.134.5](https://github.com/Artexis10/exomem/compare/v0.134.4...v0.134.5) (2026-10-23)


### Performance

* **indexes:** isolate Source census and rendering costs ([#1996](https://github.com/Artexis10/exomem/issues/1996)) ([2283258](https://github.com/Artexis10/exomem/commit/2283258771fe340a40aaf48967f83a7ef1c71972))
* **recall:** bound quote parsing and attribute resolver copies ([d8c9bac](https://github.com/Artexis10/exomem/commit/d8c9bac21a568f242ec661ab5ec9b7b752a60c3b))

## [0.134.4](https://github.com/Artexis10/exomem/compare/v0.134.3...v0.134.4) (2026-10-23)


### Performance

* **recall:** rank managed candidates from catalogue metadata ([#1990](https://github.com/Artexis10/exomem/issues/1990)) ([5e894ff](https://github.com/Artexis10/exomem/commit/5e894ff71efba004b7918d59e81f352e2da794f4))

## [0.134.3](https://github.com/Artexis10/exomem/compare/v0.134.2...v0.134.3) (2026-10-22)


### Bug Fixes

* **trace:** attribute source planning and episode housekeeping ([#1987](https://github.com/Artexis10/exomem/issues/1987)) ([7b3cb12](https://github.com/Artexis10/exomem/commit/7b3cb12d46daf3b410dfb8ae7ef66bb043075ddc))
* **trace:** distinguish semantic search phase timings ([ed5d952](https://github.com/Artexis10/exomem/commit/ed5d952a075170080cbe112bd4bde77ee4ed404e))

## [0.134.2](https://github.com/Artexis10/exomem/compare/v0.134.1...v0.134.2) (2026-10-22)


### Bug Fixes

* **mcp:** publish registry selector values as enums ([#1981](https://github.com/Artexis10/exomem/issues/1981)) ([8c0a8d5](https://github.com/Artexis10/exomem/commit/8c0a8d52aca649e6cf244e2099167d3f0954df59))

## [0.134.1](https://github.com/Artexis10/exomem/compare/v0.134.0...v0.134.1) (2026-10-22)


### Bug Fixes

* **activation:** read a spaced closed compound as its closed word ([#1978](https://github.com/Artexis10/exomem/issues/1978)) ([25dc5e0](https://github.com/Artexis10/exomem/commit/25dc5e03d9f7dce841581cabb6974d5d96ee9001))

## [0.134.0](https://github.com/Artexis10/exomem/compare/v0.133.0...v0.134.0) (2026-10-22)


### Features

* cover read_memory in latency canary ([#1972](https://github.com/Artexis10/exomem/issues/1972)) ([a098b79](https://github.com/Artexis10/exomem/commit/a098b79da738ecba771929fffced3b3fa493d455))


### Bug Fixes

* **deps:** upgrade certifi to 2026.10.19 for GHSA-6q48-6c7w-9gw2 ([#1977](https://github.com/Artexis10/exomem/issues/1977)) ([6cb3074](https://github.com/Artexis10/exomem/commit/6cb307486ae9807a5e949765d3275d2661b1a4be))
* refresh Cloud plugin listings and Dot E branding ([#1968](https://github.com/Artexis10/exomem/issues/1968)) ([d6c4d3c](https://github.com/Artexis10/exomem/commit/d6c4d3cfabc3f9b54d52c82baabdfd16d3bec339))

## [0.133.0](https://github.com/Artexis10/exomem/compare/v0.132.8...v0.133.0) (2026-10-21)


### Features

* add opt-in ONNX reranker backend ([#1971](https://github.com/Artexis10/exomem/issues/1971)) ([a080a94](https://github.com/Artexis10/exomem/commit/a080a947e4dc41d67bfc60e702fbc4b55c84b5d2))

## [0.132.8](https://github.com/Artexis10/exomem/compare/v0.132.7...v0.132.8) (2026-10-21)


### Bug Fixes

* distinguish encoder entry and encode timing ([#1966](https://github.com/Artexis10/exomem/issues/1966)) ([269ea4a](https://github.com/Artexis10/exomem/commit/269ea4aa529d4328b5770910b5d1f9d10fefa52a))

## [0.132.7](https://github.com/Artexis10/exomem/compare/v0.132.6...v0.132.7) (2026-10-21)


### Bug Fixes

* keep source counts local to index planning ([#1964](https://github.com/Artexis10/exomem/issues/1964)) ([a9c8bf8](https://github.com/Artexis10/exomem/commit/a9c8bf8be83554a2702500aad8fafb7856175551))

## [0.132.6](https://github.com/Artexis10/exomem/compare/v0.132.5...v0.132.6) (2026-10-20)


### Bug Fixes

* **compiler:** retain task-relevant facts in categorical context ([#1961](https://github.com/Artexis10/exomem/issues/1961)) ([b112b28](https://github.com/Artexis10/exomem/commit/b112b28fc90542e5b7cb72b08a52352a135cafb6))

## [0.132.5](https://github.com/Artexis10/exomem/compare/v0.132.4...v0.132.5) (2026-10-20)


### Bug Fixes

* **collection-store:** preserve originals for compatible application rollback ([#1959](https://github.com/Artexis10/exomem/issues/1959)) ([1474f9a](https://github.com/Artexis10/exomem/commit/1474f9a3a7f4e3cc5d8cb8aa1058fb76a993dbea))


### Performance

* **file-ops:** measure semantic move preflight ([#1957](https://github.com/Artexis10/exomem/issues/1957)) ([744e65a](https://github.com/Artexis10/exomem/commit/744e65a553905625457a61718b8079268c9fbf4b))

## [0.132.4](https://github.com/Artexis10/exomem/compare/v0.132.3...v0.132.4) (2026-10-20)


### Performance

* **episode:** attribute recap commit phases ([#1954](https://github.com/Artexis10/exomem/issues/1954)) ([ab6edee](https://github.com/Artexis10/exomem/commit/ab6edee85f1f429b3ce738919709be0a995e8ca8))

## [0.132.3](https://github.com/Artexis10/exomem/compare/v0.132.2...v0.132.3) (2026-10-20)


### Bug Fixes

* **hooks:** route capture checks through the portable contract ([#1949](https://github.com/Artexis10/exomem/issues/1949)) ([6da9533](https://github.com/Artexis10/exomem/commit/6da953399d3f6964722cc9f6927b7be4f0932757))
* own background embedding lifetimes and reuse egress snapshots ([#1950](https://github.com/Artexis10/exomem/issues/1950)) ([6735472](https://github.com/Artexis10/exomem/commit/6735472d9e70a438a3501b93ff7196ba004b66c4))
* **release:** upload only selected release assets ([#1951](https://github.com/Artexis10/exomem/issues/1951)) ([5182a59](https://github.com/Artexis10/exomem/commit/5182a593d4fc64fddc39d6970db08c105ce7f77c))


### Performance

* reuse complete pending visibility during handoff ([#1953](https://github.com/Artexis10/exomem/issues/1953)) ([de32763](https://github.com/Artexis10/exomem/commit/de32763f4509a13624c6854ef26e04f257957212))

## [0.132.2](https://github.com/Artexis10/exomem/compare/v0.132.1...v0.132.2) (2026-10-20)


### Bug Fixes

* **compiler:** require complete titles for numeric-only carry ([#1946](https://github.com/Artexis10/exomem/issues/1946)) ([0c296dd](https://github.com/Artexis10/exomem/commit/0c296ddb23056a3a91aafa764b00d8a335e66292))


### Performance

* trace episode reference preparation retries ([b963a9c](https://github.com/Artexis10/exomem/commit/b963a9cbe84e002caf872581c1d3821a7f5da21f))

## [0.132.1](https://github.com/Artexis10/exomem/compare/v0.132.0...v0.132.1) (2026-10-20)


### Bug Fixes

* **context:** report visible dependency ambiguity ([#1944](https://github.com/Artexis10/exomem/issues/1944)) ([0db96ff](https://github.com/Artexis10/exomem/commit/0db96ffe039fd24c126abc9e2337f016815507ef))
* **media:** preserve valid results and decode HEIC images ([#1941](https://github.com/Artexis10/exomem/issues/1941)) ([510873e](https://github.com/Artexis10/exomem/commit/510873ebe56779ee6aef63ee914fff2511a31f10))

## [0.132.0](https://github.com/Artexis10/exomem/compare/v0.131.0...v0.132.0) (2026-10-20)


### Features

* **context:** list related pages for unresolved turns ([#1940](https://github.com/Artexis10/exomem/issues/1940)) ([af2a884](https://github.com/Artexis10/exomem/commit/af2a884d622861f65b826bc16ae5d3a4f6f98740))

## [0.131.0](https://github.com/Artexis10/exomem/compare/v0.130.1...v0.131.0) (2026-10-20)


### Features

* **collection-store:** release collection-views-v1 ([#1929](https://github.com/Artexis10/exomem/issues/1929)) ([6a35bd5](https://github.com/Artexis10/exomem/commit/6a35bd5497816187fffe796b6526d637ad8230c9))


### Bug Fixes

* **reads:** retry identity scans invalidated by owner publication ([#1937](https://github.com/Artexis10/exomem/issues/1937)) ([2342f4a](https://github.com/Artexis10/exomem/commit/2342f4a3b5d299b5ed252499ec079a2ee389c6b9))
* **recall:** keep a managed pack off a cold corpus matrix ([#1934](https://github.com/Artexis10/exomem/issues/1934)) ([23d3d5b](https://github.com/Artexis10/exomem/commit/23d3d5b06202cd65ade8ada497ba1d49c93d59fa))


### Performance

* **writes:** expose due-state persistence costs ([#1936](https://github.com/Artexis10/exomem/issues/1936)) ([8942cc5](https://github.com/Artexis10/exomem/commit/8942cc5ebc1b0b7b58dcfe272a500cbec4191b02))

## [0.130.1](https://github.com/Artexis10/exomem/compare/v0.130.0...v0.130.1) (2026-10-20)


### Bug Fixes

* **context:** keep a bare number out of rare-term name evidence ([#1930](https://github.com/Artexis10/exomem/issues/1930)) ([5e47cb3](https://github.com/Artexis10/exomem/commit/5e47cb30ab2102745845c76cf87292d4c6d18e9c))
* **media:** keep CLIP stages, fresh uploads and refused files in the queue ([#1924](https://github.com/Artexis10/exomem/issues/1924)) ([783da09](https://github.com/Artexis10/exomem/commit/783da09237fadbef36db6fb2237eee5ccf7b2ba5))
* **media:** keep PyAV below 19 so transcription decodes again ([#1919](https://github.com/Artexis10/exomem/issues/1919)) ([c96e267](https://github.com/Artexis10/exomem/commit/c96e267fa9c291e3deb6fbd782cd6dbfb0d54cf1))
* **records:** bound Records query sources and measure store latency on NTFS ([#1922](https://github.com/Artexis10/exomem/issues/1922)) ([9c6c181](https://github.com/Artexis10/exomem/commit/9c6c1814923146edc17ca18041944dd9476066c3))


### Performance

* **advisory:** skip the overlap sweep while a cold corpus matrix loads in the background ([#1933](https://github.com/Artexis10/exomem/issues/1933)) ([6e6196c](https://github.com/Artexis10/exomem/commit/6e6196c0c0c0abeec082774b5430c015cd360de8))
* **collection-store:** run edit-back census windows in slices ([#1925](https://github.com/Artexis10/exomem/issues/1925)) ([7663f78](https://github.com/Artexis10/exomem/commit/7663f78d68a1459727c59e610a353a2723d575b2))
* **collection-store:** stat-check history pages in the census and isolate refused collections ([#1928](https://github.com/Artexis10/exomem/issues/1928)) ([1aa8521](https://github.com/Artexis10/exomem/commit/1aa852187dbb33348ee78853ac1cc78d7c960830))
* **due-state:** serve an expired build while one background build replaces it ([#1932](https://github.com/Artexis10/exomem/issues/1932)) ([2cf2acf](https://github.com/Artexis10/exomem/commit/2cf2acffc9084aefc23299860f7fb5dadeb36c48))
* **lease:** reuse an operation's writer grant in nested collection-store writes ([#1926](https://github.com/Artexis10/exomem/issues/1926)) ([de649d9](https://github.com/Artexis10/exomem/commit/de649d984c0c5db98883813d7331edf722504f16))
* load a cold corpus matrix in the background, off the index lock ([#1920](https://github.com/Artexis10/exomem/issues/1920)) ([6c546e9](https://github.com/Artexis10/exomem/commit/6c546e944d0758f0fd211ff4c0885f7e22ad5599))
* **spans:** split catalogue and recall-projection waits in the call ledger ([#1931](https://github.com/Artexis10/exomem/issues/1931)) ([b4b6b54](https://github.com/Artexis10/exomem/commit/b4b6b54515ea3d594b2fb43ed7efb9d1102eb341))

## [0.130.0](https://github.com/Artexis10/exomem/compare/v0.129.0...v0.130.0) (2026-10-19)


### Features

* **cloud:** let owners export their Cloud memory and record disk use ([#1708](https://github.com/Artexis10/exomem/issues/1708)) ([1148adc](https://github.com/Artexis10/exomem/commit/1148adc20a27d7881841af79f3c8dd799e562df1))


### Bug Fixes

* bound note and unit history reads to the requested page ([#1916](https://github.com/Artexis10/exomem/issues/1916)) ([21ba9d7](https://github.com/Artexis10/exomem/commit/21ba9d7bccdd2e9689d04243b6d2c6fb835efc15))
* **cloud:** classify plugin eval writes from the command registry ([#1912](https://github.com/Artexis10/exomem/issues/1912)) ([5068540](https://github.com/Artexis10/exomem/commit/5068540d5af5e5129e6b3b2648515e8769a1c293))
* **context:** keep room for turn-ranked material behind default lenses ([#1921](https://github.com/Artexis10/exomem/issues/1921)) ([2f9255c](https://github.com/Artexis10/exomem/commit/2f9255cffed9338a6c90a4d3228d5ac50d817b5e))
* **graph:** keep a dependency on a deleted page visible to the compiler ([#1911](https://github.com/Artexis10/exomem/issues/1911)) ([2535c6c](https://github.com/Artexis10/exomem/commit/2535c6c79a15231800405524a053337fef471432))
* **graph:** keep a dependency through a shared page name visible to the compiler ([#1917](https://github.com/Artexis10/exomem/issues/1917)) ([f944d88](https://github.com/Artexis10/exomem/commit/f944d885acc397c08af4e94d8339fb324d8b04c7))


### Performance

* **collections:** reuse the coordinator connection and record the store latency baseline ([#1913](https://github.com/Artexis10/exomem/issues/1913)) ([f84f43c](https://github.com/Artexis10/exomem/commit/f84f43cfb7743eb421739b6c12d8dc2cdc861737))
* page browse_memory listings with a resumable cursor ([#1918](https://github.com/Artexis10/exomem/issues/1918)) ([43497d4](https://github.com/Artexis10/exomem/commit/43497d4e706fa6192d1215a6066efe4b48f028bd))
* stop rewriting the due-state projection on writes that change nothing ([#1914](https://github.com/Artexis10/exomem/issues/1914)) ([cbc581f](https://github.com/Artexis10/exomem/commit/cbc581fcbc610f7979096f8f17978945f2e9de4e))

## [0.129.0](https://github.com/Artexis10/exomem/compare/v0.128.2...v0.129.0) (2026-10-19)


### Features

* **cloud:** serve process_media on Cloud cells ([#1909](https://github.com/Artexis10/exomem/issues/1909)) ([606fb1c](https://github.com/Artexis10/exomem/commit/606fb1c4f8f0c0b517947733b1b32bfc17cac5c9))


### Bug Fixes

* **observability:** log why a lexical catch-up keeps the full pass ([#1908](https://github.com/Artexis10/exomem/issues/1908)) ([320efde](https://github.com/Artexis10/exomem/commit/320efdedbb1cd84ed3536548bd90e5f8e2fd0cd4))


### Performance

* scope the second egress pass and read tombstones once per pass ([#1907](https://github.com/Artexis10/exomem/issues/1907)) ([61c88b3](https://github.com/Artexis10/exomem/commit/61c88b342727d3b71b48362ef8a38036c6f8456b))
* time the recall parent-hint lookup as its own stage ([#1906](https://github.com/Artexis10/exomem/issues/1906)) ([c6cb767](https://github.com/Artexis10/exomem/commit/c6cb767f64b11a7575b95df11750ee0600be7704))

## [0.128.2](https://github.com/Artexis10/exomem/compare/v0.128.1...v0.128.2) (2026-10-19)


### Bug Fixes

* catch up a lagging lexical catalogue without a whole-corpus rebuild ([#1905](https://github.com/Artexis10/exomem/issues/1905)) ([c13679d](https://github.com/Artexis10/exomem/commit/c13679dca79ec0fd517df45f253927c88a8e377f))
* **compiler:** preserve unresolved subjects and source scope ([#1900](https://github.com/Artexis10/exomem/issues/1900)) ([2b90e13](https://github.com/Artexis10/exomem/commit/2b90e13e57d8ee5dcdbc4c195bee1246a635e2a4))
* **observability:** bind recall refusal and CPU diagnostics ([#1898](https://github.com/Artexis10/exomem/issues/1898)) ([eb81ed2](https://github.com/Artexis10/exomem/commit/eb81ed23f1ef221d3cfda0baa5b3ae1513cc8151))
* prepare episode references before acquiring the write guard ([078653a](https://github.com/Artexis10/exomem/commit/078653a352d5bdfa13cc1708095e8ec8f792c93f))
* replay observed edits during final catalog proof ([#1904](https://github.com/Artexis10/exomem/issues/1904)) ([f8cd6c1](https://github.com/Artexis10/exomem/commit/f8cd6c11965254a5ceb12aea356f89b60b9220e5))


### Performance

* bound recall metadata lookup to candidate paths ([#1903](https://github.com/Artexis10/exomem/issues/1903)) ([8565ea4](https://github.com/Artexis10/exomem/commit/8565ea46385e3d8f69513b1ac04054061a2f9b4b))
* **collections:** reuse connector inputs in inspection notices ([#1899](https://github.com/Artexis10/exomem/issues/1899)) ([a90121b](https://github.com/Artexis10/exomem/commit/a90121b007f0c772cc3dcaebd644d6d066d8c302))

## [0.128.1](https://github.com/Artexis10/exomem/compare/v0.128.0...v0.128.1) (2026-10-19)


### Bug Fixes

* **context:** preserve exact outgoing unit relation pointers ([#1893](https://github.com/Artexis10/exomem/issues/1893)) ([021ed9a](https://github.com/Artexis10/exomem/commit/021ed9a534f414088711dee4ef14e3e44d8b65c8))
* **governance:** require full authority for maintenance aggregates ([#1894](https://github.com/Artexis10/exomem/issues/1894)) ([955ce3c](https://github.com/Artexis10/exomem/commit/955ce3c3f3a3223a91bd3ec6fc4289ce6edc32fb))
* **recall:** retain one catalogue during selection ([#1885](https://github.com/Artexis10/exomem/issues/1885)) ([73370fc](https://github.com/Artexis10/exomem/commit/73370fcc0efb04582e28fcd0c6cc27175eca6d10))
* **recall:** retry contended watcher batches ([#1897](https://github.com/Artexis10/exomem/issues/1897)) ([3aa564e](https://github.com/Artexis10/exomem/commit/3aa564e376606e03f02804c8ca609b3d3e20a15a))


### Performance

* **collections:** avoid unrelated view reads during manifest revision ([#1892](https://github.com/Artexis10/exomem/issues/1892)) ([43d65c3](https://github.com/Artexis10/exomem/commit/43d65c3ffcfbecd08c13ed5049bf8f689ecb1db4))

## [0.128.0](https://github.com/Artexis10/exomem/compare/v0.127.5...v0.128.0) (2026-10-19)


### ⚠ BREAKING CHANGES

* **collections:** The first admitted writer upgrades an existing collection store to schema 13, even while item views remain disabled. Keep a matched pre-upgrade backup and a supported recovery route. Earlier binaries refuse the migrated store; a binary-only downgrade cannot undo the upgrade.

### Features

* **collections:** make history and routing canonical in SQLite ([5e847ad](https://github.com/Artexis10/exomem/commit/5e847ad296a19ab2eeef3d352d7d54db022b5baf))


### Bug Fixes

* **cli:** expose product command discovery in root help ([#1891](https://github.com/Artexis10/exomem/issues/1891)) ([bd159d7](https://github.com/Artexis10/exomem/commit/bd159d79b77c18751a3336e33533313760f3b45a))
* **compiler:** preserve qualifications and supersession across roles ([83f0a8f](https://github.com/Artexis10/exomem/commit/83f0a8f3cad356fffac6fdf4ab4b0060f34eb80d))
* **due:** reuse advice after first display ([#1883](https://github.com/Artexis10/exomem/issues/1883)) ([92f752d](https://github.com/Artexis10/exomem/commit/92f752d39e678c9c9eb3efb0892f8413e8bc435d))
* **history:** report unavailable revisions and qualify coverage ([#1886](https://github.com/Artexis10/exomem/issues/1886)) ([747ed16](https://github.com/Artexis10/exomem/commit/747ed1670492186470d3e7e37fee6b460c7ae0eb))
* **read:** keep pages available during link recovery ([#1880](https://github.com/Artexis10/exomem/issues/1880)) ([12cde60](https://github.com/Artexis10/exomem/commit/12cde6096e3b30008b7b7b9449aaedfe8913211b))
* **recall:** pin every admitted catalogue checkpoint ([#1877](https://github.com/Artexis10/exomem/issues/1877)) ([b11f623](https://github.com/Artexis10/exomem/commit/b11f623d012346da7c23ecab43be4b5c7eefd61d))
* **writer:** bound idempotency claim validation ([#1881](https://github.com/Artexis10/exomem/issues/1881)) ([806a37b](https://github.com/Artexis10/exomem/commit/806a37b5aba06f6864f81415cbf72851eb0d84dc))


### Performance

* **collections:** decode history paths once per transaction ([#1888](https://github.com/Artexis10/exomem/issues/1888)) ([e7d4f14](https://github.com/Artexis10/exomem/commit/e7d4f145690bc4ee5f88a6c460761b50591e822c))
* **collections:** preserve warm state during publication ([#1882](https://github.com/Artexis10/exomem/issues/1882)) ([5671ec2](https://github.com/Artexis10/exomem/commit/5671ec2513748ef3d2e1966da9d3731fbc9373c7))

## [0.127.5](https://github.com/Artexis10/exomem/compare/v0.127.4...v0.127.5) (2026-10-18)


### Bug Fixes

* **compiler:** clarify grounded follow-up recovery ([#1873](https://github.com/Artexis10/exomem/issues/1873)) ([c4e0dd3](https://github.com/Artexis10/exomem/commit/c4e0dd368a1f130b8ede81b450890d12ad67ce1d))
* **observability:** expose read preparation and catalogue waits ([#1874](https://github.com/Artexis10/exomem/issues/1874)) ([6b94032](https://github.com/Artexis10/exomem/commit/6b940328b3fb3caf7cc08ef1a15b9a3f2c4e1f0a))
* **schema:** preserve traversal profile byte guards ([#1875](https://github.com/Artexis10/exomem/issues/1875)) ([47a7366](https://github.com/Artexis10/exomem/commit/47a73662e4373abaf56898bc1daef40ee51f28f8))

## [0.127.4](https://github.com/Artexis10/exomem/compare/v0.127.3...v0.127.4) (2026-10-18)


### Bug Fixes

* **observability:** expose idempotency claim timing ([#1870](https://github.com/Artexis10/exomem/issues/1870)) ([9b127e8](https://github.com/Artexis10/exomem/commit/9b127e857dde855a67547287ec4616d72bb7e4e2))
* **recall:** reprove carried corpus and retain canary diagnostics ([#1871](https://github.com/Artexis10/exomem/issues/1871)) ([20ac8a0](https://github.com/Artexis10/exomem/commit/20ac8a0bc4c0325c1f2e24bd28c3b96798e7b2b3))

## [0.127.3](https://github.com/Artexis10/exomem/compare/v0.127.2...v0.127.3) (2026-10-18)


### Bug Fixes

* **compiler:** serve linked material without promoting partial names ([#1867](https://github.com/Artexis10/exomem/issues/1867)) ([66374d3](https://github.com/Artexis10/exomem/commit/66374d35fd4a02387e443724eb2014ebf3f7f7be))

## [0.127.2](https://github.com/Artexis10/exomem/compare/v0.127.1...v0.127.2) (2026-10-18)


### Bug Fixes

* create private owner locks and validate canary membership ([#1864](https://github.com/Artexis10/exomem/issues/1864)) ([d078f00](https://github.com/Artexis10/exomem/commit/d078f003ea47b7ac92dac1a8444e737d76b211d6))
* **recall:** retain distinct admitted statistics across snapshots ([#1863](https://github.com/Artexis10/exomem/issues/1863)) ([08423fa](https://github.com/Artexis10/exomem/commit/08423fac0040848c5f6f03ae6493704a7d4d7503))

## [0.127.1](https://github.com/Artexis10/exomem/compare/v0.127.0...v0.127.1) (2026-10-18)


### Bug Fixes

* **writer:** preserve unrelated file writes during store custody refusal ([#1860](https://github.com/Artexis10/exomem/issues/1860)) ([38f3603](https://github.com/Artexis10/exomem/commit/38f3603c7e35f1b59963aab3c76320380f625abc))


### Performance

* **recall:** reuse statistics for unchanged admitted SQL inputs ([#1855](https://github.com/Artexis10/exomem/issues/1855)) ([2a3940e](https://github.com/Artexis10/exomem/commit/2a3940ebeeb14a7f811ddc1154eb7c448022049f))

## [0.127.0](https://github.com/Artexis10/exomem/compare/v0.126.1...v0.127.0) (2026-10-18)


### Features

* **collections:** reconcile editable views through bounded watcher turns ([#1850](https://github.com/Artexis10/exomem/issues/1850)) ([50a3d6f](https://github.com/Artexis10/exomem/commit/50a3d6fc8c7e75ed434cdfd0e1d32ff95ac628c8))


### Bug Fixes

* **cloud:** preserve canonical collections in operator exports ([#1849](https://github.com/Artexis10/exomem/issues/1849)) ([72929f5](https://github.com/Artexis10/exomem/commit/72929f5b450f81ac831e4d5f88cf0dbe643c7bb4))
* preserve recall during optional reference uncertainty ([#1852](https://github.com/Artexis10/exomem/issues/1852)) ([46f5d70](https://github.com/Artexis10/exomem/commit/46f5d704e6ba191dfa1fcbb324bdb2fe1311410a))
* **service:** prepare compatible stale catalogues before cutover ([#1854](https://github.com/Artexis10/exomem/issues/1854)) ([ea42b7b](https://github.com/Artexis10/exomem/commit/ea42b7b63c810d2403692cefc9a5e7dbb2ebd5ab))

## [0.126.1](https://github.com/Artexis10/exomem/compare/v0.126.0...v0.126.1) (2026-10-18)


### Bug Fixes

* parse recall canary results through the MCP client ([#1851](https://github.com/Artexis10/exomem/issues/1851)) ([ad0046e](https://github.com/Artexis10/exomem/commit/ad0046e37bb858966b80cf674996f06ab88832b5))
* **recall:** keep file approvals below the policy ceiling ([#1842](https://github.com/Artexis10/exomem/issues/1842)) ([20ba350](https://github.com/Artexis10/exomem/commit/20ba350059568c7cfe15fb5333ec077e45c64c61))
* **recall:** share cold corpus builds through admission ([#1847](https://github.com/Artexis10/exomem/issues/1847)) ([dd0afc8](https://github.com/Artexis10/exomem/commit/dd0afc863ed7198ea96242db9a6f8746bcae8598))


### Performance

* **egress:** reuse resolution work within each terminal pass ([#1848](https://github.com/Artexis10/exomem/issues/1848)) ([a127f67](https://github.com/Artexis10/exomem/commit/a127f6773dddfb76428c9ad51ee730a027e864bb))
* reuse collection reads and proved migration imports ([#1844](https://github.com/Artexis10/exomem/issues/1844)) ([7f6c6c8](https://github.com/Artexis10/exomem/commit/7f6c6c83999b521b6eb95ad35e036ad115267374))
* reuse due projections and preserve partial recall checks ([#1846](https://github.com/Artexis10/exomem/issues/1846)) ([6122277](https://github.com/Artexis10/exomem/commit/61222773c7ee7c4ecf51a95551c279ef8611209a))

## [0.126.0](https://github.com/Artexis10/exomem/compare/v0.125.0...v0.126.0) (2026-10-18)


### Features

* install recall monitoring and scope write work ([01fe425](https://github.com/Artexis10/exomem/commit/01fe42556387c29dff45c46c9b23e81abc786996))


### Bug Fixes

* **benchmarks:** retire completed visibility before cold writes ([16ddfc9](https://github.com/Artexis10/exomem/commit/16ddfc9c8f1640a1c36c94b7945f234c4067a164))
* **collections:** preserve historical curation receipt proof ([#1837](https://github.com/Artexis10/exomem/issues/1837)) ([71e14e3](https://github.com/Artexis10/exomem/commit/71e14e3af769e148bbcddf76e0ecd325905abc31))
* preserve upload retries and parallelize CI ([#1827](https://github.com/Artexis10/exomem/issues/1827)) ([220d33c](https://github.com/Artexis10/exomem/commit/220d33cd4e622d06dbeeb6645bfe1fe8ded13e62))
* **recall:** keep admitted results available during pending recovery ([#1840](https://github.com/Artexis10/exomem/issues/1840)) ([cbb8d7d](https://github.com/Artexis10/exomem/commit/cbb8d7d5038e0fdf68991c24fc948068d6f4a730))
* **runtime:** retry catalogue repairs without client traffic ([b33929f](https://github.com/Artexis10/exomem/commit/b33929f314ea5211998194758ea2405a4c75ddcc))
* stabilize reload coverage and RAG ingestion ([#1841](https://github.com/Artexis10/exomem/issues/1841)) ([0be5d1b](https://github.com/Artexis10/exomem/commit/0be5d1bb5b95c175659f0833e710c00953e20472))


### Performance

* **collections:** reuse read leases and retain inspection caches ([0b288d6](https://github.com/Artexis10/exomem/commit/0b288d640ebec695ae80b65f779ac49a7a1c4852))

## [0.125.0](https://github.com/Artexis10/exomem/compare/v0.124.0...v0.125.0) (2026-10-17)


### Features

* **curation:** run Records steps through the collection-store writer ([#1831](https://github.com/Artexis10/exomem/issues/1831)) ([815cfe8](https://github.com/Artexis10/exomem/commit/815cfe8c1bde03202b589d846ae676a7270ca9c6))


### Bug Fixes

* **recall:** preserve concurrent reads after catalogue replacement ([#1833](https://github.com/Artexis10/exomem/issues/1833)) ([cf93d7c](https://github.com/Artexis10/exomem/commit/cf93d7c5f34e3621980af8657ed171b92f39d3db))

## [0.124.0](https://github.com/Artexis10/exomem/compare/v0.123.0...v0.124.0) (2026-10-17)


### Features

* **cloud:** make cellctl's upgrade readiness deadline configurable, 30 minutes by default ([#1829](https://github.com/Artexis10/exomem/issues/1829)) ([0f50fca](https://github.com/Artexis10/exomem/commit/0f50fca19fdf6046b0b53e5a33f4d1f7ef570700))


### Bug Fixes

* **cloud:** alert when a cell stays unready or runs low on disk ([#1826](https://github.com/Artexis10/exomem/issues/1826)) ([aebed06](https://github.com/Artexis10/exomem/commit/aebed062a920bff029a37b292e082cc02fc75745))
* **graph:** read node rows under a row-sized bound so large pages stop failing graph reads and reconcile ([#1828](https://github.com/Artexis10/exomem/issues/1828)) ([13aa8ae](https://github.com/Artexis10/exomem/commit/13aa8ae896cad0a30ec65183114b0bc68cf3fd43))


### Performance

* **collections:** resolve paths and load policy once per store-routed read ([#1823](https://github.com/Artexis10/exomem/issues/1823)) ([4af9bb9](https://github.com/Artexis10/exomem/commit/4af9bb9a8eec3fb652df1386680ed6946758c308))
* **writes:** stop rebuilding the served due list on every write ([#1825](https://github.com/Artexis10/exomem/issues/1825)) ([2bf39c4](https://github.com/Artexis10/exomem/commit/2bf39c4b135963458d9a06864ab41436274a8840))

## [0.123.0](https://github.com/Artexis10/exomem/compare/v0.122.0...v0.123.0) (2026-10-17)


### Features

* **collections:** migrate file collections into the store at a managed handoff ([#1821](https://github.com/Artexis10/exomem/issues/1821)) ([f838bc3](https://github.com/Artexis10/exomem/commit/f838bc37f64848891fc8ba44ef3bdce7519f754e))


### Performance

* **activation:** bound the retrieval carry by the turn and the rarity cap ([#1820](https://github.com/Artexis10/exomem/issues/1820)) ([5fade3a](https://github.com/Artexis10/exomem/commit/5fade3a57bf340c0908d010b2776d834d4cd60a1))

## [0.122.0](https://github.com/Artexis10/exomem/compare/v0.121.0...v0.122.0) (2026-10-17)


### Features

* **collections:** enable summary collections (records-summary-v1) ([#1818](https://github.com/Artexis10/exomem/issues/1818)) ([e28abd4](https://github.com/Artexis10/exomem/commit/e28abd4a481804792ee356424e9c3ad2415aa1b8))
* **collections:** publish store log views and apply edited log blocks ([#1815](https://github.com/Artexis10/exomem/issues/1815)) ([a0a51e0](https://github.com/Artexis10/exomem/commit/a0a51e05dddfb0f07581f30f6585816984fc858d))


### Bug Fixes

* **collections:** let a derived-rows rebuild give way to requests and stop advancing the commit generation ([#1817](https://github.com/Artexis10/exomem/issues/1817)) ([8330e63](https://github.com/Artexis10/exomem/commit/8330e63883856fdf639c4b6de82af31dcfa62231))
* **collections:** refuse file-mode writes to store collections off the store thread ([#1811](https://github.com/Artexis10/exomem/issues/1811)) ([ed4a6c0](https://github.com/Artexis10/exomem/commit/ed4a6c0b74c6c45481b8c6e2c8b244c0f54686ac))
* **collections:** refuse store steps without lease coordination, and disclose the pre-GA re-import risk ([#1814](https://github.com/Artexis10/exomem/issues/1814)) ([d87980c](https://github.com/Artexis10/exomem/commit/d87980c8eaa12def8bde1c7a4bd8f942ac465b9e))
* **graph:** publish a whole-vault pass behind when writes land during it ([#1816](https://github.com/Artexis10/exomem/issues/1816)) ([3c7c291](https://github.com/Artexis10/exomem/commit/3c7c291f7993fb0f14584f2dad6d3407d942866b))
* **operator:** stop doctor's false stale state and admit local-version wheels ([#1813](https://github.com/Artexis10/exomem/issues/1813)) ([19fe3a0](https://github.com/Artexis10/exomem/commit/19fe3a0900591a6df583754fad8db06a50b5e836))


### Performance

* **remember:** reuse the preflight relation review and enrich the corpus incrementally ([#1819](https://github.com/Artexis10/exomem/issues/1819)) ([58f0042](https://github.com/Artexis10/exomem/commit/58f004223f26b4237de1739ce3e57c94b1a691fb))

## [0.121.0](https://github.com/Artexis10/exomem/compare/v0.120.0...v0.121.0) (2026-10-16)


### Features

* **cloud:** add a fleet default for Cloud media engines ([#1798](https://github.com/Artexis10/exomem/issues/1798)) ([e9e6b34](https://github.com/Artexis10/exomem/commit/e9e6b34217fdde2c0cfe972e5d5843f823271868))
* **cloud:** give every cell the artifact broker by one fleet switch ([#1801](https://github.com/Artexis10/exomem/issues/1801)) ([a751c6f](https://github.com/Artexis10/exomem/commit/a751c6fbf255ec0cd3aed7f0c07938769d2ecdb0))
* **cloud:** rotate the K3s client CA after a lost disk ([#1799](https://github.com/Artexis10/exomem/issues/1799)) ([8eea37b](https://github.com/Artexis10/exomem/commit/8eea37b6efa4d102d7bf2e04d479d532e6ad8661))
* **collections:** apply edits of store collection views behind their own release ([#1809](https://github.com/Artexis10/exomem/issues/1809)) ([0af7447](https://github.com/Artexis10/exomem/commit/0af7447e7b2016b49330b97abd8c8662d3a63ab5))
* **collections:** export a migrated vault back to file collections ([#1782](https://github.com/Artexis10/exomem/issues/1782)) ([dc6d15a](https://github.com/Artexis10/exomem/commit/dc6d15ab58bfb5b8853a7cf5c7fa674e6d043627))
* **collections:** recover a stale migration and an unfinished export ([#1803](https://github.com/Artexis10/exomem/issues/1803)) ([8778331](https://github.com/Artexis10/exomem/commit/8778331d32c323f4f55a87dbadfaca99d5cb256a))
* **collections:** refuse store collection views in the file tools ([#1796](https://github.com/Artexis10/exomem/issues/1796)) ([eeb53ee](https://github.com/Artexis10/exomem/commit/eeb53ee0e94e457bbae30d76ca2f4b8c5d2c4e4d))


### Bug Fixes

* **collections:** refuse a rollback target that cannot read the store, and finish earlier releases' intents ([#1808](https://github.com/Artexis10/exomem/issues/1808)) ([a1faeaa](https://github.com/Artexis10/exomem/commit/a1faeaa83546b2b8a41778f4c5581f0fd613b272))
* **governance:** complete restricted direct-read refusals at a fixed floor ([#1797](https://github.com/Artexis10/exomem/issues/1797)) ([b13bea2](https://github.com/Artexis10/exomem/commit/b13bea2e129e8be5905fe365c21de59e7b4ddcc6))
* **graph:** drain only bytes its resolver has seen ([#1795](https://github.com/Artexis10/exomem/issues/1795)) ([74764f4](https://github.com/Artexis10/exomem/commit/74764f43b014acf70f8978651eb6dd0558842c49))
* **lease:** let a process without a store runtime pass the store fence ([#1805](https://github.com/Artexis10/exomem/issues/1805)) ([d16f082](https://github.com/Artexis10/exomem/commit/d16f082602cd67cef6bf2136f8a319eed1527043))
* **mcp:** answer coded refusals with the error envelope and back off media without writer authority ([#1802](https://github.com/Artexis10/exomem/issues/1802)) ([c443769](https://github.com/Artexis10/exomem/commit/c443769ac5b9719950e3e627a27c933981586bbe))
* **media:** find Japanese OCR text by keyword and retire Cloud full-index receipts ([#1807](https://github.com/Artexis10/exomem/issues/1807)) ([1f43d73](https://github.com/Artexis10/exomem/commit/1f43d73cd6f5308ebe58fa49571fba205dae8384))
* **watcher:** stop reading Exomem's own writes as outside edits ([#1804](https://github.com/Artexis10/exomem/issues/1804)) ([a854dfa](https://github.com/Artexis10/exomem/commit/a854dfa9e652babc1c600431457aa57c0e95fdbc))
* **writes:** hash both images as written so CRLF pages retry and chain ([#1792](https://github.com/Artexis10/exomem/issues/1792)) ([41ce313](https://github.com/Artexis10/exomem/commit/41ce313deacb2b7ff2b371f1c2bdaf799d5398f4))


### Performance

* **writes:** run writes, boundary holders and reads ahead of bulk passes ([#1806](https://github.com/Artexis10/exomem/issues/1806)) ([007e217](https://github.com/Artexis10/exomem/commit/007e21760e0ee3793ece583087c65cfa4012a4c4))

## [0.120.0](https://github.com/Artexis10/exomem/compare/v0.119.0...v0.120.0) (2026-10-16)


### Features

* **cloud:** fit flannel to the private link, rehearse agent-token rotation and record WireGuard keys ([#1787](https://github.com/Artexis10/exomem/issues/1787)) ([2717266](https://github.com/Artexis10/exomem/commit/2717266b89958e5f0a097cf63a1e6b2f2edcb6ca))
* **cloud:** move a healthy cell to a new claim through a fresh stopped backup ([#1790](https://github.com/Artexis10/exomem/issues/1790)) ([22b6c2f](https://github.com/Artexis10/exomem/commit/22b6c2f9d8ab6b06a7248604a9a35538ea153b1e))


### Bug Fixes

* **collections:** let an upgraded writer migrate a store an earlier release wrote ([#1794](https://github.com/Artexis10/exomem/issues/1794)) ([9b3c252](https://github.com/Artexis10/exomem/commit/9b3c25244f1fd96d2e22e0ddfbea013b6fb26497))

## [0.119.0](https://github.com/Artexis10/exomem/compare/v0.118.0...v0.119.0) (2026-10-16)


### Features

* **cloud:** add the public status DNS record ([#1767](https://github.com/Artexis10/exomem/issues/1767)) ([395d67b](https://github.com/Artexis10/exomem/commit/395d67b933b02d48d615bca1d68e18c9dd06c325))
* **cloud:** alert on degraded cell arrays and full thin pools on dedicated hosts ([#1785](https://github.com/Artexis10/exomem/issues/1785)) ([db92e00](https://github.com/Artexis10/exomem/commit/db92e002a75bdca812dd8d58595ba984595c002f))
* **collections:** add lossless native storage and bounded reads ([#1761](https://github.com/Artexis10/exomem/issues/1761)) ([7609317](https://github.com/Artexis10/exomem/commit/76093177c180d81978658ee17cceb118b040c57d))
* **collections:** add the offline collections migrate behind a dark release fence ([#1773](https://github.com/Artexis10/exomem/issues/1773)) ([f8d8b4d](https://github.com/Artexis10/exomem/commit/f8d8b4ddaa67b75330830cd1d03bc64d91185a67))
* **infra:** publish Cloud images for amd64 and arm64 ([#1666](https://github.com/Artexis10/exomem/issues/1666)) ([c4cb581](https://github.com/Artexis10/exomem/commit/c4cb58136b86b45ae3927308750040ed563befbb))
* **lease:** retire a collection store fence for a downgrade ([#1774](https://github.com/Artexis10/exomem/issues/1774)) ([d384823](https://github.com/Artexis10/exomem/commit/d384823dd529bf78e73c57cd00a704b13be216bb))
* **media:** recover preserved originals in any client ([#1778](https://github.com/Artexis10/exomem/issues/1778)) ([2bebe85](https://github.com/Artexis10/exomem/commit/2bebe85f303fbf17d0d3111febeadba344accf48))
* support governed corrections within semantic units ([#1765](https://github.com/Artexis10/exomem/issues/1765)) ([6d4413e](https://github.com/Artexis10/exomem/commit/6d4413ef943755af86c61df914e6a6a098a7f65f))
* **viewer:** add a bounded governed global map ([#1755](https://github.com/Artexis10/exomem/issues/1755)) ([1ab4ae3](https://github.com/Artexis10/exomem/commit/1ab4ae32ce25b5cb7061abf85e7e885318179cac))


### Bug Fixes

* **infra:** preserve shared worker profile in foundation output ([#1764](https://github.com/Artexis10/exomem/issues/1764)) ([7bf88c0](https://github.com/Artexis10/exomem/commit/7bf88c0588c0c12eb5e47cfa67ec99c9099d0fcf))
* replace the repository's symlinks with regular files ([#1781](https://github.com/Artexis10/exomem/issues/1781)) ([d4bddcc](https://github.com/Artexis10/exomem/commit/d4bddcc495c341509138be7b8ee94a3d7739dd8b))


### Performance

* **activation:** stop re-proving tombstones, the due-state parse and the store marker per path ([#1788](https://github.com/Artexis10/exomem/issues/1788)) ([3eb09ff](https://github.com/Artexis10/exomem/commit/3eb09ff5590fda9c0e6b32a5a7b06dd965668679))
* answer memory references from the identity projection and cover graph checkpoints ([#1776](https://github.com/Artexis10/exomem/issues/1776)) ([58cb0f6](https://github.com/Artexis10/exomem/commit/58cb0f6141246c4d9f314bce33d122d812a4acb1))
* batch new typed collection rows ([#1763](https://github.com/Artexis10/exomem/issues/1763)) ([dcdf488](https://github.com/Artexis10/exomem/commit/dcdf48841e421a70e801cf26ccc498ad6155e30f))
* **collections:** parse the store marker once and fold ownership once per entry ([#1775](https://github.com/Artexis10/exomem/issues/1775)) ([0502dac](https://github.com/Artexis10/exomem/commit/0502dac996682df83a366361ef27568c911d35f6))
* **graph:** create the graph schema in one transaction ([#1784](https://github.com/Artexis10/exomem/issues/1784)) ([759fccb](https://github.com/Artexis10/exomem/commit/759fccbb1f4d601387b291181861955a6c8089c5))
* **lexical:** probe parent hints by primary key instead of scanning every page ([#1783](https://github.com/Artexis10/exomem/issues/1783)) ([018c252](https://github.com/Artexis10/exomem/commit/018c252ef6c85d2da6307bd316a3b01ec05b0f5a))

## [0.118.0](https://github.com/Artexis10/exomem/compare/v0.117.3...v0.118.0) (2026-10-16)


### Features

* add attributed context refresh within an agent turn ([#1736](https://github.com/Artexis10/exomem/issues/1736)) ([09e3f18](https://github.com/Artexis10/exomem/commit/09e3f184e4b854f7a6901fd8ce10aa9e1782efe6))
* **cloud:** add optional functional health jobs ([#1752](https://github.com/Artexis10/exomem/issues/1752)) ([71e2e27](https://github.com/Artexis10/exomem/commit/71e2e271bb98b6704eee8666ef5403017fbf5fc5))
* **cloud:** observe paid storage expansion ([#1762](https://github.com/Artexis10/exomem/issues/1762)) ([0b442ec](https://github.com/Artexis10/exomem/commit/0b442eca61b0ccf22f11f28ca15f8ebe75499283))
* identify Cloud Home activity by authenticated app ([#1760](https://github.com/Artexis10/exomem/issues/1760)) ([f11f1f5](https://github.com/Artexis10/exomem/commit/f11f1f5cafbc3fb56382cfc7e907572de380a2b3))


### Bug Fixes

* **benchmarks:** bound receipt rename history auditing ([#1768](https://github.com/Artexis10/exomem/issues/1768)) ([facd8a5](https://github.com/Artexis10/exomem/commit/facd8a5f6fea7986fe8473a66e2ae82675a2a0a0))
* **graph:** log incomplete index components ([#1757](https://github.com/Artexis10/exomem/issues/1757)) ([5242941](https://github.com/Artexis10/exomem/commit/52429412f910edf25f3b6caec27a23446b7ee3e5))
* **server:** start stdio workers when the pipe opens ([#1769](https://github.com/Artexis10/exomem/issues/1769)) ([62289ed](https://github.com/Artexis10/exomem/commit/62289ed32e4e8d1ad9c201ef54b9367f42cea300))


### Performance

* **embeddings:** scan service vectors in physical order ([#1759](https://github.com/Artexis10/exomem/issues/1759)) ([8ab4239](https://github.com/Artexis10/exomem/commit/8ab4239170d5bc32e5633c3e65eae1ccc22d0941))
* **semantic:** patch one edited page without rebuilding the corpus ([#1771](https://github.com/Artexis10/exomem/issues/1771)) ([9e5ec94](https://github.com/Artexis10/exomem/commit/9e5ec9465af1fd78b6f7cc287ba1fcf6ca9be242))

## [0.117.3](https://github.com/Artexis10/exomem/compare/v0.117.2...v0.117.3) (2026-10-14)


### Performance

* **recall:** decide the carry release gate once per query, not per matched row ([#1753](https://github.com/Artexis10/exomem/issues/1753)) ([06dfca3](https://github.com/Artexis10/exomem/commit/06dfca35870278b296c91eeb7cf1f0834326f984))

## [0.117.2](https://github.com/Artexis10/exomem/compare/v0.117.1...v0.117.2) (2026-10-14)


### Bug Fixes

* **agent:** clarify context tools and durable memory guidance ([#1738](https://github.com/Artexis10/exomem/issues/1738)) ([57d4180](https://github.com/Artexis10/exomem/commit/57d4180cb622e014b466bccbccf6be0afa23ff48))
* align Cloud memory profiling and launch contracts ([#1741](https://github.com/Artexis10/exomem/issues/1741)) ([cf31a10](https://github.com/Artexis10/exomem/commit/cf31a10b441d3419a983ad89c9e3eae27162ab15))
* **auth:** preserve slow first refresh redemptions ([#1742](https://github.com/Artexis10/exomem/issues/1742)) ([8395543](https://github.com/Artexis10/exomem/commit/83955430104a22c2a32ebee9875c2e1220ab22ae))
* **embeddings:** preserve bounded catch-up after batch publication ([#1747](https://github.com/Artexis10/exomem/issues/1747)) ([ea0998e](https://github.com/Artexis10/exomem/commit/ea0998e6405161eb847132ecd4d2ca6123ecffdf))
* **governance:** preserve private inventory during schema inspection ([#1744](https://github.com/Artexis10/exomem/issues/1744)) ([bf61036](https://github.com/Artexis10/exomem/commit/bf610365490643becad51c5233ceb4b75e82d2d0))
* **hooks:** refresh activation commands without explicit state homes ([#1740](https://github.com/Artexis10/exomem/issues/1740)) ([681839a](https://github.com/Artexis10/exomem/commit/681839a6c224b99ba88e9c5bd38e5904900d1f74))
* **import:** preserve maintenance backoff during status polling ([#1745](https://github.com/Artexis10/exomem/issues/1745)) ([8902167](https://github.com/Artexis10/exomem/commit/8902167743e50f0c1946a57cabac1b507eb4f721))
* **observability:** attribute bounded disk vector scoring ([#1750](https://github.com/Artexis10/exomem/issues/1750)) ([c7d4d34](https://github.com/Artexis10/exomem/commit/c7d4d34c9c0768e2579a107080ca17ac341884ab))
* **recall:** reuse governed membership and observe slow phases ([#1737](https://github.com/Artexis10/exomem/issues/1737)) ([f55a738](https://github.com/Artexis10/exomem/commit/f55a738248d8736ce8a5831e3e604884d73c482f))
* **service:** initialize managed worker native thread limits ([#1748](https://github.com/Artexis10/exomem/issues/1748)) ([997393f](https://github.com/Artexis10/exomem/commit/997393fd0e860a6938ed4d0f6b79ae2dc9d41ead))

## [0.117.1](https://github.com/Artexis10/exomem/compare/v0.117.0...v0.117.1) (2026-10-13)


### Bug Fixes

* **collections:** support first-store setup on a single host ([#1735](https://github.com/Artexis10/exomem/issues/1735)) ([b628ec2](https://github.com/Artexis10/exomem/commit/b628ec2ccd8917e63d16e4510eccaf6f03f2d3ab))
* **import:** preserve jobs during writer contention ([#1739](https://github.com/Artexis10/exomem/issues/1739)) ([78492c3](https://github.com/Artexis10/exomem/commit/78492c3e6b54bfc5f9b272cc8226b23647c95591))
* **registry:** admit consumed history snapshots ([#1726](https://github.com/Artexis10/exomem/issues/1726)) ([990c1c9](https://github.com/Artexis10/exomem/commit/990c1c9878e8d51949a9c30d8aec66ee8acc15ca))

## [0.117.0](https://github.com/Artexis10/exomem/compare/v0.116.0...v0.117.0) (2026-10-13)


### Features

* **exomem:** serve Cloud Home's owner facts over MCP ([#1710](https://github.com/Artexis10/exomem/issues/1710)) ([861f5e9](https://github.com/Artexis10/exomem/commit/861f5e98c7156ac8a6c6760e3696727e02e00e07))


### Bug Fixes

* **activity:** count terminal recall publication ([#1724](https://github.com/Artexis10/exomem/issues/1724)) ([a53eccf](https://github.com/Artexis10/exomem/commit/a53eccf16a4a5a3abc4e96f165f773ada004b6f5))
* **planning:** expose governed collection discovery ([#1723](https://github.com/Artexis10/exomem/issues/1723)) ([ce536c9](https://github.com/Artexis10/exomem/commit/ce536c9642ca6b79f86b6d80f9cd34e93510f583))

## [0.116.0](https://github.com/Artexis10/exomem/compare/v0.115.0...v0.116.0) (2026-10-12)


### Features

* **bench:** add the f33 referent-capture driver ([#1681](https://github.com/Artexis10/exomem/issues/1681)) ([f7360d2](https://github.com/Artexis10/exomem/commit/f7360d2a727c2f59b4730c8de1c851befc80c456))
* **cloud:** import protected archives through plain cells ([#1692](https://github.com/Artexis10/exomem/issues/1692)) ([b2999e4](https://github.com/Artexis10/exomem/commit/b2999e4f6b099666daa1bd8f7f0b23c38bee3e94))
* deliver governed registry writes and relevant due advice ([34c1a76](https://github.com/Artexis10/exomem/commit/34c1a76a4f05b9045c2834711ab9f3b6d3096453))
* derived import collections that rebuild from their sources ([#1678](https://github.com/Artexis10/exomem/issues/1678)) ([61f2071](https://github.com/Artexis10/exomem/commit/61f2071454de43a27389c96dff36ab50fafb9b13))
* **governance:** enforce connector ceilings and sound activation evidence ([#1645](https://github.com/Artexis10/exomem/issues/1645)) ([0febcbe](https://github.com/Artexis10/exomem/commit/0febcbe009b060394b4fdbe31d4474a903eb322e))
* **import:** preserve mixed JSON values with type guards ([#1693](https://github.com/Artexis10/exomem/issues/1693)) ([c3f6278](https://github.com/Artexis10/exomem/commit/c3f6278278e141626e50d6beecae0b504afe93c0))
* **observability:** make latency coverage and deadlines inspectable ([#1697](https://github.com/Artexis10/exomem/issues/1697)) ([0096035](https://github.com/Artexis10/exomem/commit/0096035a2effc327e1d21790e09b3983600167e5))
* **uploads:** large uploads for agents, larger pulls and a streamed vault publish ([#1680](https://github.com/Artexis10/exomem/issues/1680)) ([6c6795a](https://github.com/Artexis10/exomem/commit/6c6795ab338f05efe3bd59e272fdb67332ce3f42))


### Bug Fixes

* bound relation provenance work and balance CI shards ([#1713](https://github.com/Artexis10/exomem/issues/1713)) ([8b3a455](https://github.com/Artexis10/exomem/commit/8b3a45540dde98cd52a1a92822c55b9dea55819a))
* **cloud:** handle completed native CLI imports ([#1705](https://github.com/Artexis10/exomem/issues/1705)) ([5482170](https://github.com/Artexis10/exomem/commit/5482170bf3eeedecacc993b7136397257b740de5))
* compare both Cloud backup roots before restore startup ([#1704](https://github.com/Artexis10/exomem/issues/1704)) ([79169f1](https://github.com/Artexis10/exomem/commit/79169f12946c3ed019d74eeffb6b6dca6d9e2801))
* **infra:** configure Cloud import bucket rules ([#1703](https://github.com/Artexis10/exomem/issues/1703)) ([5cdb58a](https://github.com/Artexis10/exomem/commit/5cdb58a3a0733a4e80b61706b5359c8a03298cb1))
* **observability:** record final activation abstention ([#1694](https://github.com/Artexis10/exomem/issues/1694)) ([f808648](https://github.com/Artexis10/exomem/commit/f80864884df920a4073a46d641d761adb2ab8925))
* prepare bytecode before installed commands run ([#1702](https://github.com/Artexis10/exomem/issues/1702)) ([89f71cf](https://github.com/Artexis10/exomem/commit/89f71cfe3ad35366e692c8d3519579e435da0ad5))
* **recall:** mark recall warming until the build job first plans ([#1686](https://github.com/Artexis10/exomem/issues/1686)) ([7475a59](https://github.com/Artexis10/exomem/commit/7475a59e8dba24c0b11be1d6d42b1990b1de0cb5))
* **records:** expose store discovery and verify the installed S1 journey ([#1689](https://github.com/Artexis10/exomem/issues/1689)) ([6a52b06](https://github.com/Artexis10/exomem/commit/6a52b06e811715daee53fe8e8cf6095403d861a9))
* **release:** publish every artifact from one path and heal a skipped publish ([#1688](https://github.com/Artexis10/exomem/issues/1688)) ([12c2583](https://github.com/Artexis10/exomem/commit/12c25831c81c01bfa23353ff40eb7954e17463bd))


### Performance

* **activation:** stop carry and role lanes rereading the corpus on long turns ([#1671](https://github.com/Artexis10/exomem/issues/1671)) ([ae43f69](https://github.com/Artexis10/exomem/commit/ae43f69b501d0b85d2c5e8bca6bee2f88d3b7909))
* **activation:** update the activation index in proportion to the change ([#1685](https://github.com/Artexis10/exomem/issues/1685)) ([0622bee](https://github.com/Artexis10/exomem/commit/0622bee97681217e990ccdfa3b408b52cf6c8f1b))
* **recall:** stop loading every unit vector on each query ([#1667](https://github.com/Artexis10/exomem/issues/1667)) ([c5051ac](https://github.com/Artexis10/exomem/commit/c5051acf524219268d528a419af4fa5eb35f8ee5))
* reuse immutable anchor lexical facts ([#1718](https://github.com/Artexis10/exomem/issues/1718)) ([c5a795e](https://github.com/Artexis10/exomem/commit/c5a795ed54f86810fe57571ca3a7ebbbb703fe6a))

## [0.115.0](https://github.com/Artexis10/exomem/compare/v0.114.0...v0.115.0) (2026-10-11)


### Features

* **bench:** file the referent-capture family f33 as amendment sequence 7 ([#1674](https://github.com/Artexis10/exomem/issues/1674)) ([71d4889](https://github.com/Artexis10/exomem/commit/71d4889e8751d496fff909fdeb5a27dfb39ce8d2))
* bring in large exports through resumable uploads, archive members and nested imports ([#1662](https://github.com/Artexis10/exomem/issues/1662)) ([07f2a2f](https://github.com/Artexis10/exomem/commit/07f2a2f7a452a111b0bfe3bd329c1be68e7b4282))
* **collections:** add the read-only collections-store migration preflight ([#1644](https://github.com/Artexis10/exomem/issues/1644)) ([6eee39e](https://github.com/Artexis10/exomem/commit/6eee39e5d87b9574d9a78b9f1b25d07cdb955847))
* **collections:** read sync-provider evidence from a registry ([#1651](https://github.com/Artexis10/exomem/issues/1651)) ([c91cae5](https://github.com/Artexis10/exomem/commit/c91cae5fe576db6a684c220361be0cb9b0d9f8df))
* **infra:** add the Cloud restore drill and in-place restore ([#1641](https://github.com/Artexis10/exomem/issues/1641)) ([28d5f06](https://github.com/Artexis10/exomem/commit/28d5f0659a52af974c5c023161836ecc7b441525))
* **ingress:** preserve a whole export owner-only over local ingress ([#1648](https://github.com/Artexis10/exomem/issues/1648)) ([754e910](https://github.com/Artexis10/exomem/commit/754e910062a53f2500c96c7d5c5ac1c43b292bcb))
* **media:** process documents and OCR inside Cloud cells under memory brakes ([#1661](https://github.com/Artexis10/exomem/issues/1661)) ([18b2006](https://github.com/Artexis10/exomem/commit/18b2006a94e264c237b985aa5de9b4d607d427bc))
* **planning:** read Planning values from a governed vocabulary registry ([#1640](https://github.com/Artexis10/exomem/issues/1640)) ([5c38c1f](https://github.com/Artexis10/exomem/commit/5c38c1f2bfa99b5b5cda7b20facee225100c5d1f))
* **review:** make the Dreamer run and show each family's effect ([#1659](https://github.com/Artexis10/exomem/issues/1659)) ([66f6e91](https://github.com/Artexis10/exomem/commit/66f6e91f7778f7fcc9b7a843a08cd444765a0c14))
* **vocabulary:** classify note types through a note-type registry ([#1647](https://github.com/Artexis10/exomem/issues/1647)) ([fb74f8c](https://github.com/Artexis10/exomem/commit/fb74f8c57fd808895183a1d7587f2ef7bbeb5de8))
* **vocabulary:** classify page lifecycle through a status registry ([#1630](https://github.com/Artexis10/exomem/issues/1630)) ([7b242bf](https://github.com/Artexis10/exomem/commit/7b242bfa8499d59a130c00b333da12df022740ee))


### Bug Fixes

* **find:** admit each lane's candidates instead of sizing recall by the admitted corpus ([#1660](https://github.com/Artexis10/exomem/issues/1660)) ([6d0bc68](https://github.com/Artexis10/exomem/commit/6d0bc68395b6960542cb8f8b468d7033b4cc3563))
* **recall:** build an imported vault even after an early live write ([#1677](https://github.com/Artexis10/exomem/issues/1677)) ([bce4521](https://github.com/Artexis10/exomem/commit/bce4521277c4fba6138bf95d75c987c63eb3ecfc))
* **recall:** serve the building index during an initial build ([#1657](https://github.com/Artexis10/exomem/issues/1657)) ([70fe0a5](https://github.com/Artexis10/exomem/commit/70fe0a578326d1a53143c4b52d3d9d9123967993))
* **semantic:** restore validate and carry latency after the status registry ([#1649](https://github.com/Artexis10/exomem/issues/1649)) ([be02a0e](https://github.com/Artexis10/exomem/commit/be02a0ee796b762aaa0661729f9db414f005f8d4))


### Performance

* **collections:** load store libraries only for summary creates ([#1642](https://github.com/Artexis10/exomem/issues/1642)) ([28bf8fc](https://github.com/Artexis10/exomem/commit/28bf8fc85b8950b7869d01051d2756bcc513c384))

## [0.114.0](https://github.com/Artexis10/exomem/compare/v0.113.0...v0.114.0) (2026-10-09)


### Features

* **collections:** add the SQLite summary core with field admission ([#1624](https://github.com/Artexis10/exomem/issues/1624)) ([1f178c9](https://github.com/Artexis10/exomem/commit/1f178c90f3422e3d4df6ce2353f537eb9b61592f))

## [0.113.0](https://github.com/Artexis10/exomem/compare/v0.112.0...v0.113.0) (2026-10-09)


### Features

* **infra:** admit Cloud database clients from the server node ([#1634](https://github.com/Artexis10/exomem/issues/1634)) ([0d4d94b](https://github.com/Artexis10/exomem/commit/0d4d94bb3fa3e261cb25ed6bd442b066dc04a6e6))
* **infra:** retire the control database's private path ([#1636](https://github.com/Artexis10/exomem/issues/1636)) ([4b34879](https://github.com/Artexis10/exomem/commit/4b34879ee6d1718aae4d8f97477ac53590d41ad0))
* **sources:** make source reclassification previewed and reversible ([#1632](https://github.com/Artexis10/exomem/issues/1632)) ([762653a](https://github.com/Artexis10/exomem/commit/762653a0c0030b65898355983664efcb435ca0a9))

## [0.112.0](https://github.com/Artexis10/exomem/compare/v0.111.1...v0.112.0) (2026-10-08)


### Features

* **infra:** consume shared Substrate control ownership ([#1629](https://github.com/Artexis10/exomem/issues/1629)) ([57b432e](https://github.com/Artexis10/exomem/commit/57b432efa74fefb17b28c0f9131fa0cd67dcb332))
* **vocabulary:** add shared packs and reversible registry edits ([#1623](https://github.com/Artexis10/exomem/issues/1623)) ([e844290](https://github.com/Artexis10/exomem/commit/e844290a16b298fa30edfefea5e38d9951d54973))

## [0.111.1](https://github.com/Artexis10/exomem/compare/v0.111.0...v0.111.1) (2026-10-08)


### Bug Fixes

* **media:** avoid repeated idle ledger reads ([#1622](https://github.com/Artexis10/exomem/issues/1622)) ([69213df](https://github.com/Artexis10/exomem/commit/69213df9655e49bae51f9e58f9aff0504025b749))

## [0.111.0](https://github.com/Artexis10/exomem/compare/v0.110.0...v0.111.0) (2026-10-08)


### Features

* **capture:** require meaningful source kinds for agent capture ([#1616](https://github.com/Artexis10/exomem/issues/1616)) ([b7188ca](https://github.com/Artexis10/exomem/commit/b7188ca60f2eff15db512691235c0ad431bd3d24))


### Bug Fixes

* **ci:** let the bounded latency suite complete ([#1619](https://github.com/Artexis10/exomem/issues/1619)) ([2f6a2a1](https://github.com/Artexis10/exomem/commit/2f6a2a10bda5cdec2f5e2fd2c22ba362546d9519))
* **hooks:** restore readable citations after compaction ([#1617](https://github.com/Artexis10/exomem/issues/1617)) ([0323553](https://github.com/Artexis10/exomem/commit/0323553658ee1b4be6f8fd668e7076106a10f773))

## [0.110.0](https://github.com/Artexis10/exomem/compare/v0.109.0...v0.110.0) (2026-10-07)


### Features

* **cloud:** grow local cells online and rehearse node-loss recovery with an S3 test double ([#1603](https://github.com/Artexis10/exomem/issues/1603)) ([37bfb11](https://github.com/Artexis10/exomem/commit/37bfb11753ca0e912b202b5577553f2eb14065ba))
* **governance:** keep standalone raw originals owner-only until explicit release; defer hosted read protection until tenant-owner binding ([#1581](https://github.com/Artexis10/exomem/issues/1581)) ([8c96fd4](https://github.com/Artexis10/exomem/commit/8c96fd4b1ded6d9b072454c8fb805c8672f56a16))
* **records:** recover corrected file rows and bind exact episode origins ([#1607](https://github.com/Artexis10/exomem/issues/1607)) ([2e77ac3](https://github.com/Artexis10/exomem/commit/2e77ac33e97d61e3967e062588a8d41ce7021fa5))
* **upkeep:** add episode-recap fold and profile summary upkeep ([#1600](https://github.com/Artexis10/exomem/issues/1600)) ([6fcdb69](https://github.com/Artexis10/exomem/commit/6fcdb69a956a077e15ffcd25e17e41f46a93951e))


### Bug Fixes

* **activation:** read file paths as references and carry links from served units ([#1604](https://github.com/Artexis10/exomem/issues/1604)) ([68c2e4a](https://github.com/Artexis10/exomem/commit/68c2e4a619bda61152704277b5f31f0afd7db3dd))
* **activation:** select permitted context before disclosure ([#1614](https://github.com/Artexis10/exomem/issues/1614)) ([8365f0e](https://github.com/Artexis10/exomem/commit/8365f0e929c33db805b49a964f953964bc90c0ac))
* **cloud:** keep ONNX telemetry out of durable cell state ([#1610](https://github.com/Artexis10/exomem/issues/1610)) ([2379822](https://github.com/Artexis10/exomem/commit/237982241222712866119f5b3ebaef2cf39abd85))
* **resources:** skip GPU polling when automatic mode changes are inactive ([#1615](https://github.com/Artexis10/exomem/issues/1615)) ([c18d8b5](https://github.com/Artexis10/exomem/commit/c18d8b5086f915083de565fb7fcfd176cdb16b44))


### Performance

* **cloud:** set chart and cellctl defaults to 512Mi and 125m per cell ([#1605](https://github.com/Artexis10/exomem/issues/1605)) ([fb087a3](https://github.com/Artexis10/exomem/commit/fb087a3ef580d1b50199a3888cd4383242d8e637))
* **cloud:** ship bge-m3 alone in the cloud image after the multilingual cutover ([#1608](https://github.com/Artexis10/exomem/issues/1608)) ([6325bb9](https://github.com/Artexis10/exomem/commit/6325bb9a7a5336a05b47d0b5f988714c10fe1c2a))

## [0.109.0](https://github.com/Artexis10/exomem/compare/v0.108.0...v0.109.0) (2026-10-06)


### Features

* **cloud:** run cloud cells on local disks with hourly snapshot backups ([#1597](https://github.com/Artexis10/exomem/issues/1597)) ([622a8fa](https://github.com/Artexis10/exomem/commit/622a8faf62491b5061561bf6e8a252b6203a1baf))
* **graph:** land relation targets with a #fragment on the unit ([#1587](https://github.com/Artexis10/exomem/issues/1587)) ([a441291](https://github.com/Artexis10/exomem/commit/a441291506470e6c7bae06fa74d87bf1107e5640))
* **infra:** bootstrap dedicated K3s agents that Terraform does not create ([#1595](https://github.com/Artexis10/exomem/issues/1595)) ([f242d54](https://github.com/Artexis10/exomem/commit/f242d5434e6487b685b4fcba180e9c7e819d5849))


### Bug Fixes

* **policy:** check every container when a chart renders a null container list ([#1593](https://github.com/Artexis10/exomem/issues/1593)) ([fd86426](https://github.com/Artexis10/exomem/commit/fd8642666fddc45b8f88e0bf7f87062a4bfe7cd4))
* **sensing:** cap sensed pairs per page pair and serve every caller ([#1599](https://github.com/Artexis10/exomem/issues/1599)) ([24a35d9](https://github.com/Artexis10/exomem/commit/24a35d9eb43133712e7ed31b125da1d0862e1058))


### Performance

* **cloud:** cut the idle CPU left in cells and cellctl ([#1601](https://github.com/Artexis10/exomem/issues/1601)) ([9a5bcf1](https://github.com/Artexis10/exomem/commit/9a5bcf178b4460437d13c63956ede9918e1f570e))
* **k3s:** prune expired etcd snapshot records and age out unused images ([#1594](https://github.com/Artexis10/exomem/issues/1594)) ([06ae915](https://github.com/Artexis10/exomem/commit/06ae9150d8fa67559304c5d2d4987c5bcd0be2b7))

## [0.108.0](https://github.com/Artexis10/exomem/compare/v0.107.0...v0.108.0) (2026-10-06)


### Features

* **context:** retain independently requested context coverage ([#1576](https://github.com/Artexis10/exomem/issues/1576)) ([95cd4c6](https://github.com/Artexis10/exomem/commit/95cd4c6f8132d6be56ef70dece0c7bd4d37fd847))
* **infra:** administer Exomem hosts over NetBird with no public SSH ([#1588](https://github.com/Artexis10/exomem/issues/1588)) ([bfbeeaf](https://github.com/Artexis10/exomem/commit/bfbeeaf1654a525108085501badbc1f9f7cf08bf))


### Bug Fixes

* share one tokeniser and one frontmatter grammar; consolidate lifecycle fsync ([#1589](https://github.com/Artexis10/exomem/issues/1589)) ([d81e669](https://github.com/Artexis10/exomem/commit/d81e669a8ad71c7d63993a66dda5537cb27d1f7e))


### Performance

* **cloud:** cut idle cell CPU and memory ([#1584](https://github.com/Artexis10/exomem/issues/1584)) ([38798c7](https://github.com/Artexis10/exomem/commit/38798c7b701792525885f42e3ddbe57bd58fbcd1))
* **context:** keep the conversation qualifier scan cheap over a whole candidate set ([#1591](https://github.com/Artexis10/exomem/issues/1591)) ([b65d5c9](https://github.com/Artexis10/exomem/commit/b65d5c9c2812064b05d9d22c19c79299f4cb120b))

## [0.107.0](https://github.com/Artexis10/exomem/compare/v0.106.0...v0.107.0) (2026-10-05)


### Features

* **cloud:** add opt-in shared worker capacity and placement ([#1571](https://github.com/Artexis10/exomem/issues/1571)) ([398df71](https://github.com/Artexis10/exomem/commit/398df718ae2f6df8440eacad9cc2c7f98f160725))
* **memory:** retain evidence, guarded corrections and multi-topic context ([#1569](https://github.com/Artexis10/exomem/issues/1569)) ([b46bc93](https://github.com/Artexis10/exomem/commit/b46bc9343ff9420fe4172f1c9b0a0128bb0ac244))
* **query:** add declared indexes and authenticated row pages ([#1566](https://github.com/Artexis10/exomem/issues/1566)) ([65e2358](https://github.com/Artexis10/exomem/commit/65e2358a8e6cd888f1912e062cdabe1767462b18))


### Bug Fixes

* **bootstrap:** align quick-start recall ordering ([#1572](https://github.com/Artexis10/exomem/issues/1572)) ([3becd9b](https://github.com/Artexis10/exomem/commit/3becd9b8825361d8b40366157a0e41261275fcca))
* **cloud:** keep background warming from competing with recall ([#1574](https://github.com/Artexis10/exomem/issues/1574)) ([fa74c4a](https://github.com/Artexis10/exomem/commit/fa74c4a93d5c502a95652e69634f1594d13fd488))
* **plugin:** accept deduplicating capture in directory checks ([#1568](https://github.com/Artexis10/exomem/issues/1568)) ([80f1a5a](https://github.com/Artexis10/exomem/commit/80f1a5abc2152b2cf17fa78ec6bf59e7ceb3a40d))
* **plugins:** exclude local credential readers from Cloud hooks ([#1575](https://github.com/Artexis10/exomem/issues/1575)) ([1266ccc](https://github.com/Artexis10/exomem/commit/1266ccc06594812ec74bbf525da8b7168e2919c3))
* **release:** query evidence runs by exact source commit ([#1577](https://github.com/Artexis10/exomem/issues/1577)) ([f9b7841](https://github.com/Artexis10/exomem/commit/f9b78412bd9057f5329bacb51f8a26bf7d5d825a))

## [0.106.0](https://github.com/Artexis10/exomem/compare/v0.105.0...v0.106.0) (2026-10-05)


### Features

* **collections:** add SQLite storage foundation ([#1559](https://github.com/Artexis10/exomem/issues/1559)) ([641c71c](https://github.com/Artexis10/exomem/commit/641c71c68affeb1f0bf123943c97ee2f27467969))
* **query:** add bounded SQLite admission and legacy execution ([#1563](https://github.com/Artexis10/exomem/issues/1563)) ([1a6133f](https://github.com/Artexis10/exomem/commit/1a6133f10c1611a83720b00652bda92a66150a77))


### Bug Fixes

* bound bulk progress turns by elapsed time ([#1565](https://github.com/Artexis10/exomem/issues/1565)) ([91ab871](https://github.com/Artexis10/exomem/commit/91ab87127167b6f1099587fa037ebf4f15a972ba))
* charge the bulk progress grace wait once ([#1567](https://github.com/Artexis10/exomem/issues/1567)) ([05056f5](https://github.com/Artexis10/exomem/commit/05056f5562a573d038d12c90e1cd6c0019c04f45))
* **compiler:** retain bounded multi-topic material evidence ([#1560](https://github.com/Artexis10/exomem/issues/1560)) ([c075543](https://github.com/Artexis10/exomem/commit/c075543be77154b9e320d436987fd03178f76417))
* **mcp:** clarify bounded conversation in server instructions ([#1562](https://github.com/Artexis10/exomem/issues/1562)) ([1fa3b64](https://github.com/Artexis10/exomem/commit/1fa3b646ed3cd4731a7964cf38452307190185fd))
* reuse resolver vocabulary across conversation segments ([#1570](https://github.com/Artexis10/exomem/issues/1570)) ([751e12d](https://github.com/Artexis10/exomem/commit/751e12d76b39207edd9157309c5b7172d95c768f))
* **store:** keep Python 3.11 paths outside borrowed resource wrappers ([#1564](https://github.com/Artexis10/exomem/issues/1564)) ([90b4a68](https://github.com/Artexis10/exomem/commit/90b4a68399f3c3b64bab128e7c78bb66f7a995cd))

## [0.105.0](https://github.com/Artexis10/exomem/compare/v0.104.0...v0.105.0) (2026-10-04)


### Features

* **mcp:** reduce tool metadata and clarify guarded workflows ([bf293c5](https://github.com/Artexis10/exomem/commit/bf293c55320b1e40549696efe857f5dd59ca7353))


### Bug Fixes

* **cloud:** prioritize inline advisory disk scans ([#1558](https://github.com/Artexis10/exomem/issues/1558)) ([706191e](https://github.com/Artexis10/exomem/commit/706191e801185082b4f1d510a83461ff34afe4db))
* **cloud:** reduce advisory token checks and exclude unavailable capacity ([#1557](https://github.com/Artexis10/exomem/issues/1557)) ([14bf0a8](https://github.com/Artexis10/exomem/commit/14bf0a87b75fa5207c12ee6e9e284b951c571d88))
* **compiler:** keep implicit carry relevant to the requested subject ([#1553](https://github.com/Artexis10/exomem/issues/1553)) ([315dca1](https://github.com/Artexis10/exomem/commit/315dca1daf8ca8aec920c6c556952acc23b61358))

## [0.104.0](https://github.com/Artexis10/exomem/compare/v0.103.0...v0.104.0) (2026-10-04)


### Features

* **activation:** serve bounded category material with fresh registry context ([#1544](https://github.com/Artexis10/exomem/issues/1544)) ([c09cc9c](https://github.com/Artexis10/exomem/commit/c09cc9c2d47ba96a434186c3f773cd721ef10d51))
* **cloud:** keep recall warm and recover indexed writes within service budgets ([#1533](https://github.com/Artexis10/exomem/issues/1533)) ([c1472fb](https://github.com/Artexis10/exomem/commit/c1472fb70f50115079c0f51de359c9749c30874a))
* **cloud:** reserve dedicated agents for selected cells ([#1549](https://github.com/Artexis10/exomem/issues/1549)) ([9f1863e](https://github.com/Artexis10/exomem/commit/9f1863ef54c7ecaef3d86a6915cfb1d69967546e))
* **coordination:** fence collection-store writers and retain committed heads ([#1547](https://github.com/Artexis10/exomem/issues/1547)) ([d9e86c3](https://github.com/Artexis10/exomem/commit/d9e86c3ca5636e86f9541b25f0fe50198316a4f1))
* **query:** add the dark shared query foundation ([#1546](https://github.com/Artexis10/exomem/issues/1546)) ([84a075b](https://github.com/Artexis10/exomem/commit/84a075be5d27fac9a86887c4ff4d3e4f0a00226a))
* **state:** check optional compatibility before managed upgrades ([#1550](https://github.com/Artexis10/exomem/issues/1550)) ([ec2f46f](https://github.com/Artexis10/exomem/commit/ec2f46f8c008075d0ce7934b40afad56ed1ac123))


### Bug Fixes

* **cloud:** deliver artifact keys and inspect rollout isolation ([#1542](https://github.com/Artexis10/exomem/issues/1542)) ([961dbf4](https://github.com/Artexis10/exomem/commit/961dbf42cf352b6dd7364f5a5550ae61f120c2b5))
* **cloud:** let the operator observe capacity metrics ([#1548](https://github.com/Artexis10/exomem/issues/1548)) ([c1757d9](https://github.com/Artexis10/exomem/commit/c1757d9e03229fd0ba24e9fdff885032ad05ecf9))
* **mcp:** scope bootstrap guidance to the Exomem API ([#1543](https://github.com/Artexis10/exomem/issues/1543)) ([f955829](https://github.com/Artexis10/exomem/commit/f955829bddb8b1a763aae49ba99836871dae772c))

## [0.103.0](https://github.com/Artexis10/exomem/compare/v0.102.6...v0.103.0) (2026-10-03)


### Features

* **cloud:** preserve client files through a confined artifact broker ([#1536](https://github.com/Artexis10/exomem/issues/1536)) ([182a550](https://github.com/Artexis10/exomem/commit/182a5505d371b5e31799805cecfd1620678a1cf8))


### Bug Fixes

* **activation:** guard persisted learned names against visible claims ([#1535](https://github.com/Artexis10/exomem/issues/1535)) ([b9454a9](https://github.com/Artexis10/exomem/commit/b9454a9904215fc3f0f7026945953126555f8bea))
* **activation:** qualify compound names per mention ([#1538](https://github.com/Artexis10/exomem/issues/1538)) ([c003585](https://github.com/Artexis10/exomem/commit/c003585b5d07e8ef6a2dc5458b03e9312b6773cc))
* **cloud:** reject excessively nested broker requests ([#1541](https://github.com/Artexis10/exomem/issues/1541)) ([235499f](https://github.com/Artexis10/exomem/commit/235499f03fd7b345183a6e7cda9ff7a70ea0f705))
* **hooks:** ask for an episode only after the session lands work ([#1537](https://github.com/Artexis10/exomem/issues/1537)) ([4e162c6](https://github.com/Artexis10/exomem/commit/4e162c69981f5094180759d9bb41c50599f789a2))
* **hooks:** keep every Stop-hook block to one short paragraph ([#1540](https://github.com/Artexis10/exomem/issues/1540)) ([028e129](https://github.com/Artexis10/exomem/commit/028e129731389cde31dedc192e49e2af1f167297))
* **init:** keep packaged conventions out of vault overrides ([#1529](https://github.com/Artexis10/exomem/issues/1529)) ([1eb3089](https://github.com/Artexis10/exomem/commit/1eb308989f5d89cd72e2a8939591a687ba449f4a))

## [0.102.6](https://github.com/Artexis10/exomem/compare/v0.102.5...v0.102.6) (2026-10-03)


### Bug Fixes

* **activation:** qualify complete titles per named occurrence ([#1520](https://github.com/Artexis10/exomem/issues/1520)) ([e82c7bb](https://github.com/Artexis10/exomem/commit/e82c7bb25046f4adeedfe901578faf4e9f371f2d))
* **hooks:** fire the capture nudge on landings, not reply length ([#1525](https://github.com/Artexis10/exomem/issues/1525)) ([417ccea](https://github.com/Artexis10/exomem/commit/417cceaa1de8ab356bc13f97f49726734ff20907))
* **mcp:** clarify context activation input scope ([#1522](https://github.com/Artexis10/exomem/issues/1522)) ([f402cd3](https://github.com/Artexis10/exomem/commit/f402cd3aa4445eec3d0bfa018735b5951821f462))
* **recall:** resolve private identity evidence only when needed ([#1523](https://github.com/Artexis10/exomem/issues/1523)) ([ac4a91e](https://github.com/Artexis10/exomem/commit/ac4a91e9850f01cb669bbee5ab275dc7f95046bf))

## [0.102.5](https://github.com/Artexis10/exomem/compare/v0.102.4...v0.102.5) (2026-10-02)


### Bug Fixes

* **cloud:** resolve actionable directory tool findings ([#1518](https://github.com/Artexis10/exomem/issues/1518)) ([21e1e45](https://github.com/Artexis10/exomem/commit/21e1e459f8b29ab059d0f144b86a561f3f0cf57c))
* **infra:** name the shared Substrate control host clearly ([#1513](https://github.com/Artexis10/exomem/issues/1513)) ([5177e50](https://github.com/Artexis10/exomem/commit/5177e50a1952d318252544c363e43d590caa4ac4))
* **mcp:** stabilize tool descriptions across Python versions ([#1519](https://github.com/Artexis10/exomem/issues/1519)) ([15add90](https://github.com/Artexis10/exomem/commit/15add9076a161c084375cd207c248b1cf1db329c))
* **memory:** require explicit intent to change saved engagement ([#1516](https://github.com/Artexis10/exomem/issues/1516)) ([2155c0b](https://github.com/Artexis10/exomem/commit/2155c0b82587184f2aaf9c18356c6fa7d8f1f559))
* **plugins:** make directory review examples runnable ([#1514](https://github.com/Artexis10/exomem/issues/1514)) ([cf4907c](https://github.com/Artexis10/exomem/commit/cf4907cb56dc193356e5d69843862ebe6799de70))

## [0.102.4](https://github.com/Artexis10/exomem/compare/v0.102.3...v0.102.4) (2026-10-02)


### Bug Fixes

* **skill:** preserve saved engagement settings during recall ([#1511](https://github.com/Artexis10/exomem/issues/1511)) ([9637187](https://github.com/Artexis10/exomem/commit/9637187392da7856321e408b1b229aa12aab387f))

## [0.102.3](https://github.com/Artexis10/exomem/compare/v0.102.2...v0.102.3) (2026-10-02)


### Bug Fixes

* **episode:** retain durable graph handoff through terminal fanout ([#1509](https://github.com/Artexis10/exomem/issues/1509)) ([ee3e92a](https://github.com/Artexis10/exomem/commit/ee3e92a4a6e7bf41deb46d96b2d6e73ba13fd511))

## [0.102.2](https://github.com/Artexis10/exomem/compare/v0.102.1...v0.102.2) (2026-10-02)


### Bug Fixes

* **graph:** recognize repair completion during handoff checks ([#1507](https://github.com/Artexis10/exomem/issues/1507)) ([7487e7b](https://github.com/Artexis10/exomem/commit/7487e7b29b4eca95105689838102da7f1c6d4a78))
* **hooks:** accept an owner-private group-writable config, and never create a group-writable one ([#1479](https://github.com/Artexis10/exomem/issues/1479)) ([66fe990](https://github.com/Artexis10/exomem/commit/66fe990f98532903ba18a817a9473ab935cd83b0))
* **mcp:** honor live memory engagement and truthful tool hints ([#1506](https://github.com/Artexis10/exomem/issues/1506)) ([ea32925](https://github.com/Artexis10/exomem/commit/ea3292588b8ef7ffaa34b4d5df19afe1b94eaaed))

## [0.102.1](https://github.com/Artexis10/exomem/compare/v0.102.0...v0.102.1) (2026-10-01)


### Bug Fixes

* **graph:** keep committed receipts bound to dispatch checkpoints ([#1504](https://github.com/Artexis10/exomem/issues/1504)) ([b987008](https://github.com/Artexis10/exomem/commit/b9870081c1fbd2d0ad781afcae48def3c101f6b7))

## [0.102.0](https://github.com/Artexis10/exomem/compare/v0.101.0...v0.102.0) (2026-10-01)


### Features

* **core:** deliver thread-aware context and write reliability ([#1477](https://github.com/Artexis10/exomem/issues/1477)) ([7fd5429](https://github.com/Artexis10/exomem/commit/7fd5429aa57a7ff4cd7f937f2e8825cf79ad7388))


### Bug Fixes

* **cloud:** correct provider hooks, metadata and sign-in delivery ([#1499](https://github.com/Artexis10/exomem/issues/1499)) ([e8baf6a](https://github.com/Artexis10/exomem/commit/e8baf6a6f528d38174909462354829f3cea183d3))
* **cloud:** include directory release notes ([#1502](https://github.com/Artexis10/exomem/issues/1502)) ([8f2cdfc](https://github.com/Artexis10/exomem/commit/8f2cdfc44d07d98e0d7cd5a371fcfbdb3c89e9d1))
* **graph:** prepare availability proofs outside the write boundary ([#1501](https://github.com/Artexis10/exomem/issues/1501)) ([6e00cc4](https://github.com/Artexis10/exomem/commit/6e00cc472bf062407b5f7092998e0b4a676e3be2))
* **graph:** recover first-publication races with bounded backup waits ([#1503](https://github.com/Artexis10/exomem/issues/1503)) ([fac6ee2](https://github.com/Artexis10/exomem/commit/fac6ee24ab3be5071291863f61c8e4b397d8f18d))

## [0.101.0](https://github.com/Artexis10/exomem/compare/v0.100.0...v0.101.0) (2026-10-01)


### Features

* **plugins:** distribute Exomem Cloud from one canonical skill core ([#1480](https://github.com/Artexis10/exomem/issues/1480)) ([0398d86](https://github.com/Artexis10/exomem/commit/0398d86d544744d02a955b1a0a462789164500cb))


### Bug Fixes

* **activation:** prevent hidden pages from changing recent context ([#1497](https://github.com/Artexis10/exomem/issues/1497)) ([080be40](https://github.com/Artexis10/exomem/commit/080be407c0d9d5ea51f163eca53525041d3c0032))
* **helm:** keep Cloud lifecycle scheduler active ([#1490](https://github.com/Artexis10/exomem/issues/1490)) ([9cdcea4](https://github.com/Artexis10/exomem/commit/9cdcea434f38380c6de79f5033b0430f20762d4a))
* **onnx:** preserve runtime shape through hosted log redaction ([#1494](https://github.com/Artexis10/exomem/issues/1494)) ([c603525](https://github.com/Artexis10/exomem/commit/c60352507004fac34b45165c92f325b8a4f2aeca))
* **plugins:** clear Cloud launch privacy and packaging gates ([#1498](https://github.com/Artexis10/exomem/issues/1498)) ([b1df5b6](https://github.com/Artexis10/exomem/commit/b1df5b608bb68bd6fdf9da47ff97bb2c441d2c5a))
* **scripts:** close stdin for codex exec in codex_task.sh ([#1488](https://github.com/Artexis10/exomem/issues/1488)) ([b0e1cfa](https://github.com/Artexis10/exomem/commit/b0e1cfad5064fb07cb6a9f0da7d9852481165410))


### Performance

* **cloud:** share served ONNX weights between cells on a node ([#1489](https://github.com/Artexis10/exomem/issues/1489)) ([dd34fb2](https://github.com/Artexis10/exomem/commit/dd34fb27b8b4d1d005bace4a38fc525b3609a1e7))
* **index:** bound embedding build and publication memory ([#1495](https://github.com/Artexis10/exomem/issues/1495)) ([3a28695](https://github.com/Artexis10/exomem/commit/3a286951a70e307ff717d36d8f5871bbb51b9be7))

## [0.100.0](https://github.com/Artexis10/exomem/compare/v0.99.0...v0.100.0) (2026-09-30)


### Features

* **ingest:** add bounded dataset source cards and text previews ([#1163](https://github.com/Artexis10/exomem/issues/1163)) ([ef132bc](https://github.com/Artexis10/exomem/commit/ef132bc2646bda8b96cfbc14bab6984264260ebf))


### Bug Fixes

* **activation:** never let the current-state resolver name a withheld page ([#1485](https://github.com/Artexis10/exomem/issues/1485)) ([b314026](https://github.com/Artexis10/exomem/commit/b3140262dfac4934193634c95198cd376b0422b6))
* **governance:** reject malformed UTF-8 on MCP stdio ([#1475](https://github.com/Artexis10/exomem/issues/1475)) ([92aaea8](https://github.com/Artexis10/exomem/commit/92aaea88fd56ed8a25fa62e2f9c491283374a0f1))
* **hooks:** install into yadm alternate sources ([#1474](https://github.com/Artexis10/exomem/issues/1474)) ([2f9032f](https://github.com/Artexis10/exomem/commit/2f9032fc47446d1305cf6d4a5db4c7eb3e768c32))
* **recall:** build the dense index for a vault that predates its first start ([#1483](https://github.com/Artexis10/exomem/issues/1483)) ([a5b86a9](https://github.com/Artexis10/exomem/commit/a5b86a9449862f682817ee1073f74eab47d840c9))


### Performance

* **cell:** measure cell memory and return freed heap after model reaps ([#1478](https://github.com/Artexis10/exomem/issues/1478)) ([db4646e](https://github.com/Artexis10/exomem/commit/db4646e9e70723c50aaeb3df637eb4703eb1479e))

## [0.99.0](https://github.com/Artexis10/exomem/compare/v0.98.0...v0.99.0) (2026-09-30)


### Features

* **cloud:** encode cloud-cell recall with bge-m3 and re-embed on one encoder ([#1471](https://github.com/Artexis10/exomem/issues/1471)) ([061a2a2](https://github.com/Artexis10/exomem/commit/061a2a2c1937c8a2fdda9a3b76b6a2493ad84d22))


### Bug Fixes

* **upgrade:** upgrade a second service without touching the default one ([#1476](https://github.com/Artexis10/exomem/issues/1476)) ([8acc77c](https://github.com/Artexis10/exomem/commit/8acc77c4863298f1b8fc555f4dbce788ad860304))

## [0.98.0](https://github.com/Artexis10/exomem/compare/v0.97.0...v0.98.0) (2026-09-30)


### Features

* wave B-D batch: activation quality, CJK, identity, resolver, sensed model, attachments, ingress ([#1444](https://github.com/Artexis10/exomem/issues/1444)) ([ddc7aac](https://github.com/Artexis10/exomem/commit/ddc7aac9bd8d9d82e23f18a3e3e22c7d5c226579))


### Bug Fixes

* **graph:** prove an inherited graph sidecar once, never on a bounded path ([#1460](https://github.com/Artexis10/exomem/issues/1460)) ([c44eaa0](https://github.com/Artexis10/exomem/commit/c44eaa0bfce8432ecceeb0701c7c45e25cb939ed))
* restore the multilingual embeddings gate after the activation batch ([#1462](https://github.com/Artexis10/exomem/issues/1462)) ([109a1a8](https://github.com/Artexis10/exomem/commit/109a1a8c9fe9c587bf1013c08426fe505570ec1f))

## [0.97.0](https://github.com/Artexis10/exomem/compare/v0.96.0...v0.97.0) (2026-09-28)


### Features

* **cloud:** isolate the edge and split operator access ([#1418](https://github.com/Artexis10/exomem/issues/1418)) ([895e17a](https://github.com/Artexis10/exomem/commit/895e17a72caebc0011e03f2fc5cb2f8c721aa8f5))
* **cloud:** unpacker and runbook for the owner's vault restore ([#1442](https://github.com/Artexis10/exomem/issues/1442)) ([2ccc5ca](https://github.com/Artexis10/exomem/commit/2ccc5ca8dc539a82ab2e7e6ee8b4256e758be1e7))


### Bug Fixes

* **ansible:** ship control-database WAL at least once a minute ([#1426](https://github.com/Artexis10/exomem/issues/1426)) ([53ac15a](https://github.com/Artexis10/exomem/commit/53ac15a2d1df2ace61e828de678d663cf89f4a39))
* **cloud:** keep cell health answerable during index builds, and give cells 3Gi ([#1446](https://github.com/Artexis10/exomem/issues/1446)) ([362ffb0](https://github.com/Artexis10/exomem/commit/362ffb0dc89501a19642e0a4bea2b851eab6e238))

## [0.96.0](https://github.com/Artexis10/exomem/compare/v0.95.2...v0.96.0) (2026-09-28)


### Features

* keyless continuity, incident routing, dreamer families and graph convergence under writes ([#1424](https://github.com/Artexis10/exomem/issues/1424)) ([84f95bc](https://github.com/Artexis10/exomem/commit/84f95bc914dfa999d347f71103b899f075d195fb))

## [0.95.2](https://github.com/Artexis10/exomem/compare/v0.95.1...v0.95.2) (2026-09-27)


### Bug Fixes

* **cloud:** give cell backup keys listBuckets and replace keys without it ([#1422](https://github.com/Artexis10/exomem/issues/1422)) ([4024cd0](https://github.com/Artexis10/exomem/commit/4024cd03ea8beeff222b76087e6da22e9da70fb9))

## [0.95.1](https://github.com/Artexis10/exomem/compare/v0.95.0...v0.95.1) (2026-09-27)


### Bug Fixes

* **cloud:** expose only the Cloud MCP routes and unblock Traefik rollouts ([#1417](https://github.com/Artexis10/exomem/issues/1417)) ([d900c59](https://github.com/Artexis10/exomem/commit/d900c5967bc92506c12a65cf73a56886083f27ed))
* **upgrade:** carry a standby-built lexical catalogue across a schema bump ([#1419](https://github.com/Artexis10/exomem/issues/1419)) ([c670656](https://github.com/Artexis10/exomem/commit/c6706566b0ae1dc50e8d3450730e5b0f2f440179))

## [0.95.0](https://github.com/Artexis10/exomem/compare/v0.94.0...v0.95.0) (2026-09-27)


### Features

* **activation:** learn names and referential cues from the agent's corrections ([#1380](https://github.com/Artexis10/exomem/issues/1380)) ([1abb81c](https://github.com/Artexis10/exomem/commit/1abb81c79702045a3b301634dd6905b3c8a9a703))
* **cloud:** prepare backup storage in the existing B2 account ([#1404](https://github.com/Artexis10/exomem/issues/1404)) ([e31aa26](https://github.com/Artexis10/exomem/commit/e31aa26d4b676f5c7a50196667231d2a12183f0e))
* **observability:** record which hostname a request arrived on ([#1415](https://github.com/Artexis10/exomem/issues/1415)) ([c84a2e7](https://github.com/Artexis10/exomem/commit/c84a2e71cd7da4ccc0a9d4492dfee59e417d343b))


### Bug Fixes

* **cellctl:** paginate B2 file versions before deletion ([#1402](https://github.com/Artexis10/exomem/issues/1402)) ([8062421](https://github.com/Artexis10/exomem/commit/8062421557c1e87eb70e3e27bcc4b8f8cec890ad))
* **ci:** run Cloud chart tests after dependency build ([#1408](https://github.com/Artexis10/exomem/issues/1408)) ([c3253cd](https://github.com/Artexis10/exomem/commit/c3253cd96ae763dd4c4ccfda17ff067f5656f03e))
* **cloud:** keep legacy workers stopped across Helm upgrades ([#1406](https://github.com/Artexis10/exomem/issues/1406)) ([f57a7c2](https://github.com/Artexis10/exomem/commit/f57a7c208be3b153f7bdae7a016226c4b6dd2795))
* **cloud:** omit legacy database hook while paused ([#1411](https://github.com/Artexis10/exomem/issues/1411)) ([9ed4d2e](https://github.com/Artexis10/exomem/commit/9ed4d2e5e590b69c7a34c3665e3585957a080b1b))
* **cloud:** preserve database TLS identity on private connections ([#1405](https://github.com/Artexis10/exomem/issues/1405)) ([f6d893b](https://github.com/Artexis10/exomem/commit/f6d893b1baedf975a27ad4666bcb552b79131078))
* **cloud:** publish complete production secret registry ([#1410](https://github.com/Artexis10/exomem/issues/1410)) ([4b9f8f0](https://github.com/Artexis10/exomem/commit/4b9f8f02a0911aa61e1e025969b1d5341fe8f141))
* **fast-ack:** preserve visibility and advisories through recovery ([#1379](https://github.com/Artexis10/exomem/issues/1379)) ([5af64d8](https://github.com/Artexis10/exomem/commit/5af64d84c53fd13cd2c8e261c1bcac8ffdac210e))
* harden routing, setup and managed hook upgrades ([#1383](https://github.com/Artexis10/exomem/issues/1383)) ([36a636d](https://github.com/Artexis10/exomem/commit/36a636dd34865105108b7c8f45d00930b145488c))
* **test:** reconcile hosted gateway and admission tests on main ([#1414](https://github.com/Artexis10/exomem/issues/1414)) ([17ba04f](https://github.com/Artexis10/exomem/commit/17ba04f5f4a58da18a405b6c174f95471a347932))
* **writes:** release the write lock before recap indexing ([#1412](https://github.com/Artexis10/exomem/issues/1412)) ([0c29ca1](https://github.com/Artexis10/exomem/commit/0c29ca1c3cfa30e6693801eab4691cc0fca172c5))

## [0.94.0](https://github.com/Artexis10/exomem/compare/v0.93.0...v0.94.0) (2026-09-26)


### Features

* **activation:** add a multilingual relevance sensor on a served bge-m3 encoder ([#1381](https://github.com/Artexis10/exomem/issues/1381)) ([ca233a3](https://github.com/Artexis10/exomem/commit/ca233a3a95cdf980fb921ec3800d37ed87916815))
* **activation:** scope recent work to the conversation with a heat projection ([#1388](https://github.com/Artexis10/exomem/issues/1388)) ([0c5f70a](https://github.com/Artexis10/exomem/commit/0c5f70a43e0165f91d853b1e97875f058f33a2dc))
* **cloud:** add cellctl, the Exomem Cloud cell controller ([#1368](https://github.com/Artexis10/exomem/issues/1368)) ([8891ae2](https://github.com/Artexis10/exomem/commit/8891ae269f4f76e378a2f080cb92a0bdd8c79b59))
* **cloud:** P3 local end-to-end rehearsal (tasks 5.1-5.3) ([#1378](https://github.com/Artexis10/exomem/issues/1378)) ([4806850](https://github.com/Artexis10/exomem/commit/48068504c589ef6eecedda01d0e7cae596a5ce44))
* **cloud:** rehearse Substrate main with the stock OAuth client ([#1387](https://github.com/Artexis10/exomem/issues/1387)) ([612c3c6](https://github.com/Artexis10/exomem/commit/612c3c66935f3ebbd6f36261edc34a9619880dc0))
* **infra:** deliver complete multi-field Secrets ([#1398](https://github.com/Artexis10/exomem/issues/1398)) ([99c6742](https://github.com/Artexis10/exomem/commit/99c6742408e35b7bbc77dc7f137727d33c4597f1))
* **infra:** provision Exomem Cloud K3s agent nodes from one Terraform variable ([#1377](https://github.com/Artexis10/exomem/issues/1377)) ([9388308](https://github.com/Artexis10/exomem/commit/9388308c84e0c7f0f1849e057bd74b7c6e986592))
* **recall:** encode recall with bge-m3 on personal servers ([#1385](https://github.com/Artexis10/exomem/issues/1385)) ([eb7a093](https://github.com/Artexis10/exomem/commit/eb7a093c2d32c7705a4cd45264f00693a89ac547))
* **recall:** read every script in keyword recall ([#1366](https://github.com/Artexis10/exomem/issues/1366)) ([b007d40](https://github.com/Artexis10/exomem/commit/b007d406de6016620724c68a8d0976999e2903c7))
* **upkeep:** add the default-off dreamer for bounded background consolidation ([#1382](https://github.com/Artexis10/exomem/issues/1382)) ([4504881](https://github.com/Artexis10/exomem/commit/45048816e0883d182cae6859f1e8239e163a3da0))


### Bug Fixes

* check cloud deletion resources in cleanup order ([#1395](https://github.com/Artexis10/exomem/issues/1395)) ([3399328](https://github.com/Artexis10/exomem/commit/339932873b4e6c3829c3e84ac20f68ebcaaee617))
* **governance:** answer restricted writers as if withheld pages were absent ([#1394](https://github.com/Artexis10/exomem/issues/1394)) ([67b17d7](https://github.com/Artexis10/exomem/commit/67b17d76bbe39aaaae4d64227f4e69c6496958a8))
* **infra:** place the control database on cx23, the smallest x86 type fsn1 still sells ([#1390](https://github.com/Artexis10/exomem/issues/1390)) ([9a199dd](https://github.com/Artexis10/exomem/commit/9a199dd9efb8127e15639e608fcc18116e3b92c0))
* **infra:** route Cloud MCP directly to fleet TLS ([#1393](https://github.com/Artexis10/exomem/issues/1393)) ([bcc83cc](https://github.com/Artexis10/exomem/commit/bcc83cc8a3c6acc1a6038ff2b21a26ac8e37c87f))
* **readiness:** keep retrieval admitted after a restart's first governed write ([#1386](https://github.com/Artexis10/exomem/issues/1386)) ([9e19a33](https://github.com/Artexis10/exomem/commit/9e19a33a6d1be3145b507381f3c05c6c87335215))
* **vault:** clear inherited setgid on the private lock directory ([#1384](https://github.com/Artexis10/exomem/issues/1384)) ([f33e391](https://github.com/Artexis10/exomem/commit/f33e39122c2bb6ee3a83f45afe1de567afdf90d8))
* **vocabulary:** refuse an escaping path hint before any filesystem call ([#1400](https://github.com/Artexis10/exomem/issues/1400)) ([b0bd7da](https://github.com/Artexis10/exomem/commit/b0bd7da3f7de2671c48fa4b1ed2088be44716143))

## [0.93.0](https://github.com/Artexis10/exomem/compare/v0.92.0...v0.93.0) (2026-09-24)


### Features

* **episodes:** recap what each session worked on, for every client ([#1363](https://github.com/Artexis10/exomem/issues/1363)) ([45c93b8](https://github.com/Artexis10/exomem/commit/45c93b8088fda44cf7746025d7a5bb80be1f3228))


### Bug Fixes

* **access:** bind download tokens to their principal and decide every read before it resolves ([#1364](https://github.com/Artexis10/exomem/issues/1364)) ([dc68b06](https://github.com/Artexis10/exomem/commit/dc68b066d1954d9a4ef503c1b1af443d6b21c34d))
* **graph:** keep graph repair correct under transient failures and NFD names ([#1361](https://github.com/Artexis10/exomem/issues/1361)) ([a2c3ab0](https://github.com/Artexis10/exomem/commit/a2c3ab0fea5b1873e1a2871da3071bcd7cc319e9))

## [0.92.0](https://github.com/Artexis10/exomem/compare/v0.91.1...v0.92.0) (2026-09-23)


### Features

* **activation:** carry recent context, resolve referents and named pages ([#1358](https://github.com/Artexis10/exomem/issues/1358)) ([cd946ef](https://github.com/Artexis10/exomem/commit/cd946efa88f08f223dfefa1d2315d91c7af26752))
* **auth:** let a configured OAuth identity act as the owner ([#1356](https://github.com/Artexis10/exomem/issues/1356)) ([02d8435](https://github.com/Artexis10/exomem/commit/02d8435f020bb2b0ca7abf57f5168e831a207075))
* **cloud:** add the Exomem Cloud cell mode and image ([#1355](https://github.com/Artexis10/exomem/issues/1355)) ([cd1adb5](https://github.com/Artexis10/exomem/commit/cd1adb5199d71dd0fbb6b39c2e398c5657cd3ab1))
* **graph:** add a counts-only relation census ([#1359](https://github.com/Artexis10/exomem/issues/1359)) ([7ffb084](https://github.com/Artexis10/exomem/commit/7ffb084607566e62bd44a2a06830f045f7723455))
* **infra:** add the Exomem Cloud control database server ([#1354](https://github.com/Artexis10/exomem/issues/1354)) ([412bbfc](https://github.com/Artexis10/exomem/commit/412bbfcceb32182b7c5726455434e83b692111a0))


### Bug Fixes

* **cloud:** keep caller-chosen identifiers out of cell logs and harden cell-init ([#1360](https://github.com/Artexis10/exomem/issues/1360)) ([8a47ae2](https://github.com/Artexis10/exomem/commit/8a47ae2d03e628f6906f2ac57ab0407c1ca2cd01))
* **deps:** bump six locked packages past published advisories ([#1352](https://github.com/Artexis10/exomem/issues/1352)) ([200590e](https://github.com/Artexis10/exomem/commit/200590e5b18548e94051048b5a0fa96ac98eda30))


### Performance

* stop re-encoding text a write just encoded ([#1357](https://github.com/Artexis10/exomem/issues/1357)) ([ed1dd28](https://github.com/Artexis10/exomem/commit/ed1dd287c90f60d2bf261652034922d681886546))

## [0.91.1](https://github.com/Artexis10/exomem/compare/v0.91.0...v0.91.1) (2026-09-23)


### Bug Fixes

* stop write bursts re-running whole-vault graph repair and re-encoding chunks ([#1350](https://github.com/Artexis10/exomem/issues/1350)) ([ef4f974](https://github.com/Artexis10/exomem/commit/ef4f97449942d076805cceb2146d92bdce39e95a))

## [0.91.0](https://github.com/Artexis10/exomem/compare/v0.90.4...v0.91.0) (2026-09-21)


### Features

* **mcp:** tell every client at initialize to activate context before a substantive turn ([#1344](https://github.com/Artexis10/exomem/issues/1344)) ([17549e6](https://github.com/Artexis10/exomem/commit/17549e66683ddba3bab7d3b7cc7755767b7696d0))


### Bug Fixes

* **activation:** let a named anchor carry the packet past weak and nested rivals ([#1348](https://github.com/Artexis10/exomem/issues/1348)) ([4a5d97a](https://github.com/Artexis10/exomem/commit/4a5d97a5fc9f5968f81771af620eb21168c97630))

## [0.90.4](https://github.com/Artexis10/exomem/compare/v0.90.3...v0.90.4) (2026-09-21)


### Bug Fixes

* **egress:** decide every page a packet reference could denote before release ([#1340](https://github.com/Artexis10/exomem/issues/1340)) ([835e6f8](https://github.com/Artexis10/exomem/commit/835e6f8cf7dbcc0958c4d298e64573c517a15225))

## [0.90.3](https://github.com/Artexis10/exomem/compare/v0.90.2...v0.90.3) (2026-09-21)


### Bug Fixes

* **activation:** record the freshness key on a scheduled index build and never cache a stale packet ([#1341](https://github.com/Artexis10/exomem/issues/1341)) ([a547eaa](https://github.com/Artexis10/exomem/commit/a547eaae5f50ed810ef0ac14e6c9a81d09cf5ce0))

## [0.90.2](https://github.com/Artexis10/exomem/compare/v0.90.1...v0.90.2) (2026-09-21)


### Bug Fixes

* **activation:** give project anchors material and stop one common word resolving a page ([#1338](https://github.com/Artexis10/exomem/issues/1338)) ([26e0dfc](https://github.com/Artexis10/exomem/commit/26e0dfc70e4f3185d06d2d50c7b152d004607901))

## [0.90.1](https://github.com/Artexis10/exomem/compare/v0.90.0...v0.90.1) (2026-09-21)


### Bug Fixes

* **hosted:** refuse unwritable activation custody and prepare recovery contracts ([#1331](https://github.com/Artexis10/exomem/issues/1331)) ([4d54c52](https://github.com/Artexis10/exomem/commit/4d54c524fa243b69407298eedd24bede44ff2ff1))
* **managed:** await a stopped worker's replacement under the cold-start budget ([#1335](https://github.com/Artexis10/exomem/issues/1335)) ([a4469ff](https://github.com/Artexis10/exomem/commit/a4469ff7c66192c06b8907c9a4bf82198ef4254a))


### Performance

* **activation:** take the filesystem off the activation request path ([#1336](https://github.com/Artexis10/exomem/issues/1336)) ([e998d67](https://github.com/Artexis10/exomem/commit/e998d6753320555df20ad1b31ca9d72e7e94005e))

## [0.90.0](https://github.com/Artexis10/exomem/compare/v0.89.0...v0.90.0) (2026-09-20)


### Features

* recover episode inputs under their canonical audience ([#1327](https://github.com/Artexis10/exomem/issues/1327)) ([3719997](https://github.com/Artexis10/exomem/commit/37199979b6e2db3d1b5db5ab3e7a94afa8ea220a))


### Bug Fixes

* **activation:** bound interactive activation work under a deadline ([#1332](https://github.com/Artexis10/exomem/issues/1332)) ([513a606](https://github.com/Artexis10/exomem/commit/513a606072aa1185eaf60d1937f7005a3ebab28d))
* bound context activation work ([#1329](https://github.com/Artexis10/exomem/issues/1329)) ([d7df875](https://github.com/Artexis10/exomem/commit/d7df8750f8f3b5213989504b7d84175abeb185ae))

## [0.89.0](https://github.com/Artexis10/exomem/compare/v0.88.0...v0.89.0) (2026-09-19)


### Features

* define the closed memory loop and stage local candidates ([#1309](https://github.com/Artexis10/exomem/issues/1309)) ([7073584](https://github.com/Artexis10/exomem/commit/70735844fee79cccc079adc3b6963e2b54a414c0))
* model episode capture identity and retry history ([#1317](https://github.com/Artexis10/exomem/issues/1317)) ([7fbd9a3](https://github.com/Artexis10/exomem/commit/7fbd9a36072c5526f245900f8f66d96f69601487))
* persist episode capture history through curation ([#1322](https://github.com/Artexis10/exomem/issues/1322)) ([28871ff](https://github.com/Artexis10/exomem/commit/28871ff6f1f3d797b2cd5716e26b7dc4e0067d79))
* verify episode commits from curation evidence ([#1321](https://github.com/Artexis10/exomem/issues/1321)) ([633234e](https://github.com/Artexis10/exomem/commit/633234e6ccbdb969007cea46e9b6a4df1fa77957))


### Bug Fixes

* **benchmarks:** bind activation scoring to canonical state ([#1314](https://github.com/Artexis10/exomem/issues/1314)) ([7080dd1](https://github.com/Artexis10/exomem/commit/7080dd1e9ad1d27c7aa9819c3b65cf367200ceba))
* **benchmarks:** use product-shaped activation data and packets ([#1312](https://github.com/Artexis10/exomem/issues/1312)) ([bfa3c40](https://github.com/Artexis10/exomem/commit/bfa3c409f06ef8d4b23b846d7896d8cf95251cbd))
* **graph:** recover externally fenced barriers without stale cache publication ([#1311](https://github.com/Artexis10/exomem/issues/1311)) ([1219bd6](https://github.com/Artexis10/exomem/commit/1219bd6434ba26dcd4debd145960fb4644e14c50))
* preserve canonical domain identity across note writes ([#1315](https://github.com/Artexis10/exomem/issues/1315)) ([bcf6827](https://github.com/Artexis10/exomem/commit/bcf6827d97cd8482e642f13ea6bdc47c455ffcda))
* publish guarded navigation after governance enrollment ([#1324](https://github.com/Artexis10/exomem/issues/1324)) ([7993521](https://github.com/Artexis10/exomem/commit/799352107558dffb750bb20ed70107bcfab64a5b))
* **recall:** recognise words in every script and close the egress gap behind it ([#1307](https://github.com/Artexis10/exomem/issues/1307)) ([c5712f0](https://github.com/Artexis10/exomem/commit/c5712f025dfd800859574e16d137506c6cf22ade))
* retain safe hosted capture failure diagnostics ([#1323](https://github.com/Artexis10/exomem/issues/1323)) ([97dba64](https://github.com/Artexis10/exomem/commit/97dba6471cdb819b663b849848eb8393557cb3c8))

## [0.88.0](https://github.com/Artexis10/exomem/compare/v0.87.1...v0.88.0) (2026-09-19)


### Features

* **recall:** activate context on host turns with hook injection, continuity and anchor override ([#1287](https://github.com/Artexis10/exomem/issues/1287)) ([169e6de](https://github.com/Artexis10/exomem/commit/169e6debf9d2b278a43005a4ef74ebd3fb0d71db))


### Bug Fixes

* **recall:** resolve an anchor only when the turn's own words reach it ([#1300](https://github.com/Artexis10/exomem/issues/1300)) ([6cb28cf](https://github.com/Artexis10/exomem/commit/6cb28cfa198933ab76d5c5e134102f478f3519a8))

## [0.87.1](https://github.com/Artexis10/exomem/compare/v0.87.0...v0.87.1) (2026-09-18)


### Bug Fixes

* **embeddings:** reuse a page's published vectors for text a write did not change ([#1303](https://github.com/Artexis10/exomem/issues/1303)) ([c0489c4](https://github.com/Artexis10/exomem/commit/c0489c466fe5a77017e0a5d21c04bf6027d4805b))
* **graph:** publish the first graph store in WAL mode ([#1301](https://github.com/Artexis10/exomem/issues/1301)) ([04764d7](https://github.com/Artexis10/exomem/commit/04764d7ada98d905b46f74f4f1f8503021ad3b3f))

## [0.87.0](https://github.com/Artexis10/exomem/compare/v0.86.0...v0.87.0) (2026-09-18)


### Features

* **benchmarks:** context-activation utility benchmark (CCUB v0) ([#1283](https://github.com/Artexis10/exomem/issues/1283)) ([74fa5fa](https://github.com/Artexis10/exomem/commit/74fa5fa8d5d5f8ef1075803b1e86276adf73c82a))
* **latency:** watch recall latency from the ledger and surface a breach ([#1293](https://github.com/Artexis10/exomem/issues/1293)) ([83e6d5b](https://github.com/Artexis10/exomem/commit/83e6d5b2e5dd9ea6a57a895f098bcc6ddee5a916))
* **recall:** context activation — working-set compiler ([#1282](https://github.com/Artexis10/exomem/issues/1282)) ([4836ecd](https://github.com/Artexis10/exomem/commit/4836ecde5769a9f25cb13728b4eb8edbd0bb7502))


### Bug Fixes

* **hosted:** give the storage initializer a writable /tmp ([#1296](https://github.com/Artexis10/exomem/issues/1296)) ([3bc2f74](https://github.com/Artexis10/exomem/commit/3bc2f74c5a4a333242f4add71326a0875be86140))
* **hosted:** select the provisioner with the init /tmp and runtime-wait fixes ([#1299](https://github.com/Artexis10/exomem/issues/1299)) ([0c30dda](https://github.com/Artexis10/exomem/commit/0c30dda90ddd9351be2aac31f923b2fefcb1b09a))
* **hosted:** wait out a terminating runtime pod instead of refusing it ([#1297](https://github.com/Artexis10/exomem/issues/1297)) ([418e3eb](https://github.com/Artexis10/exomem/commit/418e3eb085fee683cebd990851b131181f2d35de))
* **pack:** never re-segment a media transcript to learn its chunking ([#1291](https://github.com/Artexis10/exomem/issues/1291)) ([dc19f38](https://github.com/Artexis10/exomem/commit/dc19f3871bcad27634b9d6f3f96b3258522b210d))
* **reaper:** idle means unused, not never observed empty ([#1290](https://github.com/Artexis10/exomem/issues/1290)) ([768a2a1](https://github.com/Artexis10/exomem/commit/768a2a1c4745a6faf9e9329cbdc42e88cca9f989))


### Performance

* **spans:** name the pack's phases, the encoder's caller, and a read's parts ([#1294](https://github.com/Artexis10/exomem/issues/1294)) ([cc2433d](https://github.com/Artexis10/exomem/commit/cc2433d284dbc54d8197d935803f097d8bc32f72))

## [0.86.0](https://github.com/Artexis10/exomem/compare/v0.85.5...v0.86.0) (2026-09-18)


### Features

* **observability:** name the recall time that ran outside every span ([#1288](https://github.com/Artexis10/exomem/issues/1288)) ([9e3dc61](https://github.com/Artexis10/exomem/commit/9e3dc6122badc68f5961750569aca28a20236c95))

## [0.85.5](https://github.com/Artexis10/exomem/compare/v0.85.4...v0.85.5) (2026-09-16)


### Performance

* **due-state:** keep the emission ledger beside the projection ([#1285](https://github.com/Artexis10/exomem/issues/1285)) ([0f81030](https://github.com/Artexis10/exomem/commit/0f810303ed29f748e524784196bad165d408dc6e))

## [0.85.4](https://github.com/Artexis10/exomem/compare/v0.85.3...v0.85.4) (2026-09-16)


### Performance

* **due-state:** serve the memoised block and re-ask governance per call ([#1281](https://github.com/Artexis10/exomem/issues/1281)) ([eec62c9](https://github.com/Artexis10/exomem/commit/eec62c955df309365cf956333771827fdf3d7c66))

## [0.85.3](https://github.com/Artexis10/exomem/compare/v0.85.2...v0.85.3) (2026-09-15)


### Bug Fixes

* **hosted:** select the provisioner that reissues a drained source window ([#1272](https://github.com/Artexis10/exomem/issues/1272)) ([a52b553](https://github.com/Artexis10/exomem/commit/a52b55383eb5366b72da75b56d02a9491626f895))


### Performance

* **due-state:** build the recall's due-state block in bounded work ([#1279](https://github.com/Artexis10/exomem/issues/1279)) ([d7c47f6](https://github.com/Artexis10/exomem/commit/d7c47f6d20ce503365217a41eaa68fb0cd829ea5))

## [0.85.2](https://github.com/Artexis10/exomem/compare/v0.85.1...v0.85.2) (2026-09-14)


### Performance

* **recall:** read the pack's tension pairs from stored vectors instead of re-encoding ([#1277](https://github.com/Artexis10/exomem/issues/1277)) ([8785420](https://github.com/Artexis10/exomem/commit/8785420cf584644503c9456190d0bab5a882e2b2))

## [0.85.1](https://github.com/Artexis10/exomem/compare/v0.85.0...v0.85.1) (2026-09-14)


### Bug Fixes

* **hosted:** reissue a drained source window before the migration Job reads it ([#1270](https://github.com/Artexis10/exomem/issues/1270)) ([e356b89](https://github.com/Artexis10/exomem/commit/e356b896cf1cf48df00c2415366a0696eea474ee))
* **service:** carry the standby's warm into the promoted worker and seed the adopted recall origin ([#1274](https://github.com/Artexis10/exomem/issues/1274)) ([8077464](https://github.com/Artexis10/exomem/commit/8077464e7dd704e0457bb38136ad6c4749b6d41e))

## [0.85.0](https://github.com/Artexis10/exomem/compare/v0.84.1...v0.85.0) (2026-09-14)


### Features

* **observability:** attribute a governed write's fan-out stage by stage ([#1269](https://github.com/Artexis10/exomem/issues/1269)) ([f20ccdc](https://github.com/Artexis10/exomem/commit/f20ccdcfa41ef4eda8358c77afe095c7a783c6c6))


### Bug Fixes

* **graph:** treat a receipt-covered lineage gap as covered, not as divergence ([#1266](https://github.com/Artexis10/exomem/issues/1266)) ([a92aec0](https://github.com/Artexis10/exomem/commit/a92aec0e590b88c5760e0cd57da8a33d4f7e9ece))
* **hosted:** select the provisioner that migrates fenced custody ([#1256](https://github.com/Artexis10/exomem/issues/1256)) ([4f8825b](https://github.com/Artexis10/exomem/commit/4f8825b690edd53531ec4fa85abbc938cf3223ee))
* **warmup:** adopt the inherited snapshot before admitting governed writes ([#1268](https://github.com/Artexis10/exomem/issues/1268)) ([06feaed](https://github.com/Artexis10/exomem/commit/06feaedb2c95ca1721842aeb368e258107cd3060))

## [0.84.1](https://github.com/Artexis10/exomem/compare/v0.84.0...v0.84.1) (2026-09-14)


### Bug Fixes

* **graph:** adopt the inherited snapshot unconditionally and defer a cold resolver to the queue ([#1263](https://github.com/Artexis10/exomem/issues/1263)) ([99207f5](https://github.com/Artexis10/exomem/commit/99207f5b9e0f3d0ddff89b313e5317210bbe0b19))
* **graph:** queue a fenced write's own paths instead of rebuilding the vault ([#1265](https://github.com/Artexis10/exomem/issues/1265)) ([e2538c7](https://github.com/Artexis10/exomem/commit/e2538c77f37082c13bf4cf12d9af0b3e42e9aeb4))

## [0.84.0](https://github.com/Artexis10/exomem/compare/v0.83.1...v0.84.0) (2026-09-14)


### Features

* **service:** warm the replacement worker as a standby and promote it at cutover ([#1260](https://github.com/Artexis10/exomem/issues/1260)) ([308cd25](https://github.com/Artexis10/exomem/commit/308cd25d5cea10319bd2f5fefd8220587de3cbcd))

## [0.83.1](https://github.com/Artexis10/exomem/compare/v0.83.0...v0.83.1) (2026-09-13)


### Bug Fixes

* **graph:** keep governed writes off the whole-vault rebuild path after a worker replacement ([#1257](https://github.com/Artexis10/exomem/issues/1257)) ([6c6b322](https://github.com/Artexis10/exomem/commit/6c6b32286583f836ad8dc8aee00903590dab07a0))

## [0.83.0](https://github.com/Artexis10/exomem/compare/v0.82.0...v0.83.0) (2026-09-13)


### Features

* **prominence:** tell hook-capable clients what their hooks actually read ([#1251](https://github.com/Artexis10/exomem/issues/1251)) ([df1dc1e](https://github.com/Artexis10/exomem/commit/df1dc1e49e3dd52b3483ed555108c74713f4d584))


### Bug Fixes

* **hosted:** accept the Job Kubernetes stores for vault fingerprinting ([#1250](https://github.com/Artexis10/exomem/issues/1250)) ([b922c71](https://github.com/Artexis10/exomem/commit/b922c7185c70062f5503f53dff23b1cbea8e3816))
* **hosted:** migrate fenced custody whose attestation window closed ([#1254](https://github.com/Artexis10/exomem/issues/1254)) ([28ca84d](https://github.com/Artexis10/exomem/commit/28ca84d9918ad37f801cb540cc0dae2750fd575c))
* **hosted:** select the fingerprint-proof provisioner ([#1253](https://github.com/Artexis10/exomem/issues/1253)) ([24d7bf8](https://github.com/Artexis10/exomem/commit/24d7bf8029b5917170f74c3b6af41e37c99fe573))
* **hosted:** select the recovery-capable provisioner ([#1244](https://github.com/Artexis10/exomem/issues/1244)) ([17e4c8a](https://github.com/Artexis10/exomem/commit/17e4c8a34396292d6a7ac8ef97fa55f09ea05600))
* **mutation:** reap dead pending receipts, name background holders, and never report a persisted preference as busy ([#1252](https://github.com/Artexis10/exomem/issues/1252)) ([618332d](https://github.com/Artexis10/exomem/commit/618332d32f05b1bc1b308fd7ae0a065cfddd6df4))

## [0.82.0](https://github.com/Artexis10/exomem/compare/v0.81.0...v0.82.0) (2026-09-13)


### Features

* **capture:** carry an episode-completeness sweep on the first write after a quiet interval ([#1240](https://github.com/Artexis10/exomem/issues/1240)) ([8758773](https://github.com/Artexis10/exomem/commit/87587735e5a4930d468dd9ef7cf580087303765e))
* **memory:** save engagement preferences per client context ([#1241](https://github.com/Artexis10/exomem/issues/1241)) ([f083ad6](https://github.com/Artexis10/exomem/commit/f083ad6f677a41dc26d9cd24ba20fd8cf8df1bea))


### Bug Fixes

* **edit:** let validate_only reach the leaf through the real MCP adapter ([#1245](https://github.com/Artexis10/exomem/issues/1245)) ([63c6b1a](https://github.com/Artexis10/exomem/commit/63c6b1a0893b45a9436075d8cc62b96a0948ded0))
* **hosted:** recover a first provision interrupted before registration ([#1238](https://github.com/Artexis10/exomem/issues/1238)) ([7c0f2af](https://github.com/Artexis10/exomem/commit/7c0f2af659fdf7de539b84203f8f5122c5676d5e))
* **hosted:** select verified storage-binding provisioner ([#1235](https://github.com/Artexis10/exomem/issues/1235)) ([318c835](https://github.com/Artexis10/exomem/commit/318c835cb89a11ef70156af8b682caa162434693))
* **observe:** name the safe move when a legacy page refuses an observation ([#1239](https://github.com/Artexis10/exomem/issues/1239)) ([ac00562](https://github.com/Artexis10/exomem/commit/ac00562f7d005ce2561c6dc3cd50ec1eb505ea60))

## [0.81.0](https://github.com/Artexis10/exomem/compare/v0.80.1...v0.81.0) (2026-09-13)


### Features

* **bench:** add paired downstream action utility instrument ([#1222](https://github.com/Artexis10/exomem/issues/1222)) ([5a7915b](https://github.com/Artexis10/exomem/commit/5a7915ba0333ec379609d86d508f90341a5df7cd))
* **memory:** persist engagement choices for each identity and vault ([#1233](https://github.com/Artexis10/exomem/issues/1233)) ([f8455c3](https://github.com/Artexis10/exomem/commit/f8455c3f89cd7c630232cea2b3c36adf46297e6c))


### Bug Fixes

* **bench:** separate constraint identifiers from task prose ([#1234](https://github.com/Artexis10/exomem/issues/1234)) ([5c5a5c5](https://github.com/Artexis10/exomem/commit/5c5a5c5e171807306133058368dc21580996cb3e))
* **hosted:** bind fresh governed storage before registration ([#1230](https://github.com/Artexis10/exomem/issues/1230)) ([cba5396](https://github.com/Artexis10/exomem/commit/cba5396b6f47b79eb538934f295e73361c143a53))

## [0.80.1](https://github.com/Artexis10/exomem/compare/v0.80.0...v0.80.1) (2026-09-13)


### Bug Fixes

* **bootstrap:** reuse advisory projection within each request ([#1228](https://github.com/Artexis10/exomem/issues/1228)) ([17c4482](https://github.com/Artexis10/exomem/commit/17c4482ff3fce0e7d3e3139487cea7f4080fc2aa))

## [0.80.0](https://github.com/Artexis10/exomem/compare/v0.79.0...v0.80.0) (2026-09-13)


### Features

* **review:** surface reusable artifacts and stale pending state ([#1218](https://github.com/Artexis10/exomem/issues/1218)) ([09a08a0](https://github.com/Artexis10/exomem/commit/09a08a0855e43a698e29f15310eff56e28b83bb2))
* **service:** preserve client connections during managed upgrades ([#1224](https://github.com/Artexis10/exomem/issues/1224)) ([a3e5fe9](https://github.com/Artexis10/exomem/commit/a3e5fe9a99fdefc528ec73a72ab918181b49fe61))


### Bug Fixes

* **hooks:** preserve cell routing and skip control prompts ([#1210](https://github.com/Artexis10/exomem/issues/1210)) ([edc5dc6](https://github.com/Artexis10/exomem/commit/edc5dc609f39a97308b2bbd38ba7a2727c133d3d))
* **service:** preserve queued request cancellation on Python 3.11 ([#1226](https://github.com/Artexis10/exomem/issues/1226)) ([78dc003](https://github.com/Artexis10/exomem/commit/78dc003db8e660e3bb1f10e70fa65d6aeb07565e))

## [0.79.0](https://github.com/Artexis10/exomem/compare/v0.78.0...v0.79.0) (2026-09-12)


### Features

* **records:** route observations through collection claims ([#1212](https://github.com/Artexis10/exomem/issues/1212)) ([b840d58](https://github.com/Artexis10/exomem/commit/b840d58e7f956352f20ce01e23b5a4c1550d2a28))


### Bug Fixes

* **mcp:** budget recall stages and preserve media recovery ([#1206](https://github.com/Artexis10/exomem/issues/1206)) ([e654394](https://github.com/Artexis10/exomem/commit/e6543940eaa61ead7eed189bbb66cfee14564c52))
* **provisioner:** honor completed destruction in fleet history ([#1211](https://github.com/Artexis10/exomem/issues/1211)) ([8c8b4bb](https://github.com/Artexis10/exomem/commit/8c8b4bb113d04d8a0a8c744ca31e87d0dd225fd3))
* **provisioner:** preserve lifecycle progress during capacity waits ([#1209](https://github.com/Artexis10/exomem/issues/1209)) ([04c338d](https://github.com/Artexis10/exomem/commit/04c338d3f033ce5e4cbe837e61a9a6a4a045b922))

## [0.78.0](https://github.com/Artexis10/exomem/compare/v0.77.0...v0.78.0) (2026-09-12)


### Features

* **hosted:** agent-run k3s governance migration and recovery drill ([#1180](https://github.com/Artexis10/exomem/issues/1180)) ([a8933d4](https://github.com/Artexis10/exomem/commit/a8933d467294160e306e824763594d816b25dff5))
* **hosted:** let the control plane's database sleep when the fleet is idle ([#1194](https://github.com/Artexis10/exomem/issues/1194)) ([aef167f](https://github.com/Artexis10/exomem/commit/aef167f3f0cb8f3266f8d6585af9e7548c28662b))
* **records:** hold refused writes and accept multi-line item values ([#1185](https://github.com/Artexis10/exomem/issues/1185)) ([245fc48](https://github.com/Artexis10/exomem/commit/245fc4885b758bfa66cac33d33d07ea93993cb3f))


### Bug Fixes

* **hooks:** retrieve-nudge stubs use hybrid recall and reach the REST lane ([#1203](https://github.com/Artexis10/exomem/issues/1203)) ([4c6e8ce](https://github.com/Artexis10/exomem/commit/4c6e8ce4a05160796a43f7a7889fbc63b0ff8246))
* **hosted:** accept the frozen rollback baseline when a live legacy cell is not that release ([#1182](https://github.com/Artexis10/exomem/issues/1182)) ([9bedc04](https://github.com/Artexis10/exomem/commit/9bedc042fa3275846ea60a5683a3df7ad97102b4))
* **hosted:** bind an alert transition id to its evaluation time so a counter regression cannot silence it ([#1201](https://github.com/Artexis10/exomem/issues/1201)) ([2a35e47](https://github.com/Artexis10/exomem/commit/2a35e4747c610e1eb8b94b4bd1150c106978f41e))
* **hosted:** keep a reviewer-purpose cell out of the inventory refusal once its credential expires ([#1181](https://github.com/Artexis10/exomem/issues/1181)) ([86054c0](https://github.com/Artexis10/exomem/commit/86054c0a8d9e50583a513a3097f3984bd1d9ed4b))
* **hosted:** keep the outgoing legacy cell alive through an expand and route the rollforward paths ([#1186](https://github.com/Artexis10/exomem/issues/1186)) ([0f52bf1](https://github.com/Artexis10/exomem/commit/0f52bf125ef7aef1f7d12e9f374e82159fd9e038))
* **hosted:** let a scheduler job adopt a changed cadence instead of refusing forever ([#1199](https://github.com/Artexis10/exomem/issues/1199)) ([dd07daf](https://github.com/Artexis10/exomem/commit/dd07dafcdd4ae7cd18597d275f9d852939447f5b))
* **hosted:** read a candidate's locks against its profile, not its directory name ([#1200](https://github.com/Artexis10/exomem/issues/1200)) ([4931168](https://github.com/Artexis10/exomem/commit/4931168d7b8d920154361fef29835bfcfc577c1a))
* **hosted:** validate the provisioner database at startup, not every five seconds ([#1196](https://github.com/Artexis10/exomem/issues/1196)) ([b1bbd2f](https://github.com/Artexis10/exomem/commit/b1bbd2f4ccce7af59cbc31f50bf288f22206fd60))
* **preserve:** persist the terminal before acknowledging derived state and report one state per file ([#1198](https://github.com/Artexis10/exomem/issues/1198)) ([a9262d7](https://github.com/Artexis10/exomem/commit/a9262d73dbd0a5719f7bb8d2d0b07b2290373776))
* **provisioner:** let a replay restart a single-phase operation that did nothing ([#1190](https://github.com/Artexis10/exomem/issues/1190)) ([4728b65](https://github.com/Artexis10/exomem/commit/4728b6595bfd9d132f2ac4bdb2d6dc7e27c42820))
* **provisioner:** spend the replay restart so a repeatable failure still settles ([#1192](https://github.com/Artexis10/exomem/issues/1192)) ([af64d37](https://github.com/Artexis10/exomem/commit/af64d3776f096133672e496bdf25361461abdee2))
* **provisioner:** treat the rollback of a never-applied rollforward as a no-op ([#1188](https://github.com/Artexis10/exomem/issues/1188)) ([756879a](https://github.com/Artexis10/exomem/commit/756879a961e69c3916c6dc7fb0c94e94186b216a))

## [0.77.0](https://github.com/Artexis10/exomem/compare/v0.76.1...v0.77.0) (2026-09-09)


### Features

* **hosted:** create the genesis governance store and name an unreadable one ([#1178](https://github.com/Artexis10/exomem/issues/1178)) ([dc73adc](https://github.com/Artexis10/exomem/commit/dc73adc9cafdf6626c4c2f8249d9b5d41034c6a4))
* **hosted:** make governance-v3-to-v4 a selectable migration mode ([#1175](https://github.com/Artexis10/exomem/issues/1175)) ([f2b4abc](https://github.com/Artexis10/exomem/commit/f2b4abcd9142c2d736bf55bcbd0d3c70f78a2c23))
* **provisioner:** requeue a failed governance migration under its retained checkpoint ([#1173](https://github.com/Artexis10/exomem/issues/1173)) ([329704f](https://github.com/Artexis10/exomem/commit/329704fa35b5f454a4bdc73a163a62621f6bf9d4))


### Bug Fixes

* **auth:** name the reason a session was rejected ([#1170](https://github.com/Artexis10/exomem/issues/1170)) ([d046bdd](https://github.com/Artexis10/exomem/commit/d046bddfff548b857915d806a88bbbdaaaab2131))
* **auth:** observe credential presentation and refresh outcomes ([#1172](https://github.com/Artexis10/exomem/issues/1172)) ([417b4fe](https://github.com/Artexis10/exomem/commit/417b4fefc03a870dc56a08feb9886d4d9fc75af1))
* **hosted:** mount governance migration Job data read-write in every phase ([#1176](https://github.com/Artexis10/exomem/issues/1176)) ([1e2ed2e](https://github.com/Artexis10/exomem/commit/1e2ed2e3da81650b7b5903ed02ffba3719c4150d))
* **install:** retain replaced service config and refuse vault rebinding ([#1169](https://github.com/Artexis10/exomem/issues/1169)) ([8d9191e](https://github.com/Artexis10/exomem/commit/8d9191e8d4c82b29d73419bc7fbd6e093ae7a0b4))
* **provisioner:** harden Helm history absence and pinned-chart reads ([#1177](https://github.com/Artexis10/exomem/issues/1177)) ([5561cec](https://github.com/Artexis10/exomem/commit/5561cec39e9efd9f3e0c3f4f7985869516c92905))
* **provisioner:** reconcile the operation's own pending Helm release record ([#1174](https://github.com/Artexis10/exomem/issues/1174)) ([3c52b05](https://github.com/Artexis10/exomem/commit/3c52b0555b9ee74d720c9468f886b43f65dd3cab))

## [0.76.1](https://github.com/Artexis10/exomem/compare/v0.76.0...v0.76.1) (2026-09-09)


### Bug Fixes

* **auth:** carry the RFC 9207 issuer on client redirects ([#1166](https://github.com/Artexis10/exomem/issues/1166)) ([1a5dc6a](https://github.com/Artexis10/exomem/commit/1a5dc6a0de0f929d5614ac46536259762ed5f93e))

## [0.76.0](https://github.com/Artexis10/exomem/compare/v0.75.0...v0.76.0) (2026-09-08)


### Features

* **hosted:** add custody-neutral governance migration runner ([#1131](https://github.com/Artexis10/exomem/issues/1131)) ([f92c727](https://github.com/Artexis10/exomem/commit/f92c7272c6a9ed4c9d53851f93576251c1732a0d))
* **hosted:** add custody-safe governance migration primitives ([#1127](https://github.com/Artexis10/exomem/issues/1127)) ([78edf3b](https://github.com/Artexis10/exomem/commit/78edf3b8b1194b4347f27fa7a95779ac668ef753))
* **hosted:** add guarded irreversible Helm transitions ([#1161](https://github.com/Artexis10/exomem/issues/1161)) ([c6fa37a](https://github.com/Artexis10/exomem/commit/c6fa37a624d363a6972b397d7bd87a1f95f25ede))
* **hosted:** bind control-key handoff to BWS source ([#1119](https://github.com/Artexis10/exomem/issues/1119)) ([be382ef](https://github.com/Artexis10/exomem/commit/be382efced5dbc7732185f31eb46b2aedad37202))
* **hosted:** bind governance migration Jobs to stopped cells ([#1132](https://github.com/Artexis10/exomem/issues/1132)) ([0b29e1a](https://github.com/Artexis10/exomem/commit/0b29e1abe9b19bcc3c883d304254eb1f9855c3a0))
* **hosted:** bind migration membership successors to Job evidence ([#1133](https://github.com/Artexis10/exomem/issues/1133)) ([2ec65c0](https://github.com/Artexis10/exomem/commit/2ec65c0f93868cdf2a756f4b90bf85ab49e24d34))
* **hosted:** coordinate migration and prove private readiness ([#1155](https://github.com/Artexis10/exomem/issues/1155)) ([ab95e0f](https://github.com/Artexis10/exomem/commit/ab95e0fc7a9d2ceae6e951bab245a6f3a9efb194))
* **hosted:** gate readiness and retain target recovery intent ([#1159](https://github.com/Artexis10/exomem/issues/1159)) ([778bbf0](https://github.com/Artexis10/exomem/commit/778bbf0eae6ee346076df01c4af6c5586bb849c2))
* **mcp:** upgrade to FastMCP 4.0.3 ([#1157](https://github.com/Artexis10/exomem/issues/1157)) ([96a18a0](https://github.com/Artexis10/exomem/commit/96a18a06fd6c738452d3299f8a03ba9c3e607d6b))
* **provisioner:** bind target recovery to live stopped-cell proofs ([#1162](https://github.com/Artexis10/exomem/issues/1162)) ([4a81460](https://github.com/Artexis10/exomem/commit/4a81460a112d5082ebf302a4464e6e7a4c43abdf))
* **provisioner:** enroll fresh cells before admission ([#1165](https://github.com/Artexis10/exomem/issues/1165)) ([70c9736](https://github.com/Artexis10/exomem/commit/70c973659d12a46b83ec283ecaa87e80310bd121))
* **provisioner:** wire governed rollforward lifecycle ([#1164](https://github.com/Artexis10/exomem/issues/1164)) ([abfb772](https://github.com/Artexis10/exomem/commit/abfb7724bde5a609c0650d2ded1ed1f7a2c2362f))


### Bug Fixes

* **benchmarks:** score f21 detector misses as failures ([#1122](https://github.com/Artexis10/exomem/issues/1122)) ([1821d6e](https://github.com/Artexis10/exomem/commit/1821d6eddb5ec5410308fd55dc4b4481024435bb))
* **hosted:** bind migration recovery checkpoints and provider effects ([#1138](https://github.com/Artexis10/exomem/issues/1138)) ([eb724a8](https://github.com/Artexis10/exomem/commit/eb724a835b0bc52b55148eab543ca382af964271))
* **hosted:** fence successor work through migration completion ([#1152](https://github.com/Artexis10/exomem/issues/1152)) ([16967a7](https://github.com/Artexis10/exomem/commit/16967a72aa381d9886b206309e26a99aa40c23f7))
* **hosted:** preserve actual governance schema and enrollment ([#1129](https://github.com/Artexis10/exomem/issues/1129)) ([59c869e](https://github.com/Artexis10/exomem/commit/59c869efebf1fb11ebc70790e97a03af7e15320d))
* **hosted:** preserve checkpoints and fence guarded worker effects ([#1134](https://github.com/Artexis10/exomem/issues/1134)) ([90fc035](https://github.com/Artexis10/exomem/commit/90fc035d9ff9e81bcf313424ccbb4a62c11775ac))
* **hosted:** reconcile exact migration Job cleanup and replay ([#1154](https://github.com/Artexis10/exomem/issues/1154)) ([6ddbd35](https://github.com/Artexis10/exomem/commit/6ddbd3577467e0ea6a58a8dc8119d30853426312))
* **hosted:** recover enrolled governance migration after custody expiry ([#1136](https://github.com/Artexis10/exomem/issues/1136)) ([07d28b6](https://github.com/Artexis10/exomem/commit/07d28b68f60e629743be4cfce1ef64383b2c6728))


### Performance

* reduce durable write latency with indexed dependencies ([#1121](https://github.com/Artexis10/exomem/issues/1121)) ([3331807](https://github.com/Artexis10/exomem/commit/33318071ebed7d5721e9b2b66146ffa3373a2e1b))

## [0.75.0](https://github.com/Artexis10/exomem/compare/v0.74.0...v0.75.0) (2026-09-07)


### Features

* **hosted:** stage gateway infrastructure and acceptance runner ([#1100](https://github.com/Artexis10/exomem/issues/1100)) ([db7c226](https://github.com/Artexis10/exomem/commit/db7c226913ea8db0bdedf3061bf3d0bcc0a7f152))
* keep evidence workflows responsive during indexing ([#1101](https://github.com/Artexis10/exomem/issues/1101)) ([0aa3b7e](https://github.com/Artexis10/exomem/commit/0aa3b7e51262cecb768dc6e1555ba6db6765e89d))
* **vocabulary:** guide agent-led structure with reviewed decisions ([#1105](https://github.com/Artexis10/exomem/issues/1105)) ([b78e6ca](https://github.com/Artexis10/exomem/commit/b78e6ca81bc803d007a942baa108040d3048f391))


### Bug Fixes

* harden hosted service acceptance evidence ([#1115](https://github.com/Artexis10/exomem/issues/1115)) ([38754bd](https://github.com/Artexis10/exomem/commit/38754bde5b4a157c7837a730497f0d28af600bee))
* reject redacted values before hosted secret delivery ([#1116](https://github.com/Artexis10/exomem/issues/1116)) ([fd42dcd](https://github.com/Artexis10/exomem/commit/fd42dcd49fe6af95d6160b147c6339c42f7e8d77))
* **vocabulary:** keep effect defaults compatible with Python 3.11 ([#1117](https://github.com/Artexis10/exomem/issues/1117)) ([460b99d](https://github.com/Artexis10/exomem/commit/460b99dc69512b1e65dce61fd48dacb25fe5286f))

## [0.74.0](https://github.com/Artexis10/exomem/compare/v0.73.1...v0.74.0) (2026-09-07)


### Features

* **hosted:** bind private commands to runtime identity ([#1099](https://github.com/Artexis10/exomem/issues/1099)) ([a55ce11](https://github.com/Artexis10/exomem/commit/a55ce118f3f4159cd463d2ae16b117d4cbd5d89b))
* **hosted:** smoke a live cell from inside its pod, with no client involved ([#1093](https://github.com/Artexis10/exomem/issues/1093)) ([85ec0a0](https://github.com/Artexis10/exomem/commit/85ec0a0627c0566cbe337ae8a10b55c74968c840))


### Bug Fixes

* **benchmarks:** align Exomem inputs and guest lifecycle ([#1069](https://github.com/Artexis10/exomem/issues/1069)) ([117915c](https://github.com/Artexis10/exomem/commit/117915c52b2f3d227edf21502433ed8377f9e431))
* **benchmarks:** report blocked export validation stages ([#1097](https://github.com/Artexis10/exomem/issues/1097)) ([78a6f41](https://github.com/Artexis10/exomem/commit/78a6f410ee43770e19bbc486e3a51a3bd3a9eee0))
* **scripts:** keep the promotion evidence DSN out of argv and error output ([#1092](https://github.com/Artexis10/exomem/issues/1092)) ([cb84d9a](https://github.com/Artexis10/exomem/commit/cb84d9aa3c7b7756035852e19643522b8f98ea5c))
* **tests:** reset readiness after the warm-up node instead of only unmanaging ([#1096](https://github.com/Artexis10/exomem/issues/1096)) ([5fc2e55](https://github.com/Artexis10/exomem/commit/5fc2e55db730da25dc757d8c56af6dbcf7212979))

## [0.73.1](https://github.com/Artexis10/exomem/compare/v0.73.0...v0.73.1) (2026-09-06)


### Bug Fixes

* **hosted:** admit the serving pod that carries a selected agent profile ([#1087](https://github.com/Artexis10/exomem/issues/1087)) ([56ed902](https://github.com/Artexis10/exomem/commit/56ed902b2878fe5b9323d665f2ffc42b005da7f2))
* **hosted:** let reset reclaim the canary and the stage it already could ([#1091](https://github.com/Artexis10/exomem/issues/1091)) ([48c348b](https://github.com/Artexis10/exomem/commit/48c348b7574e810c9b0384fcb9bc1ad09cbec7db))
* **hosted:** renew a cell's authorization before its window lapses ([#1090](https://github.com/Artexis10/exomem/issues/1090)) ([89abe36](https://github.com/Artexis10/exomem/commit/89abe3652bd07c14f5455b6eab57fbf53771477d))
* **schema:** document the relation disposition a compiled write requires ([#1089](https://github.com/Artexis10/exomem/issues/1089)) ([b736df9](https://github.com/Artexis10/exomem/commit/b736df9d128548395e29c371a5c02d031fdf91d5))

## [0.73.0](https://github.com/Artexis10/exomem/compare/v0.72.1...v0.73.0) (2026-09-06)


### Features

* consolidate the dogfood lifecycle doctrines, mint Hosted v5, and repair collection inventory ([#1085](https://github.com/Artexis10/exomem/issues/1085)) ([f3f235b](https://github.com/Artexis10/exomem/commit/f3f235b87ca650421e1d406595e917513e3f435b))

## [0.72.1](https://github.com/Artexis10/exomem/compare/v0.72.0...v0.72.1) (2026-09-05)


### Bug Fixes

* **hosted:** serve the agent profile the deployment selects ([#1083](https://github.com/Artexis10/exomem/issues/1083)) ([9c583fb](https://github.com/Artexis10/exomem/commit/9c583fbc4d0b406827ddd5ac6621cc17c663a55b))

## [0.72.0](https://github.com/Artexis10/exomem/compare/v0.71.0...v0.72.0) (2026-09-05)


### Features

* **bootstrap:** avoid repeating installed skill instructions ([#1078](https://github.com/Artexis10/exomem/issues/1078)) ([ee79e01](https://github.com/Artexis10/exomem/commit/ee79e01ac993141a3936bbe98e9ff1f3e96f5227))


### Bug Fixes

* **audit:** resolve KB-relative supersession pointers ([#1070](https://github.com/Artexis10/exomem/issues/1070)) ([97e7549](https://github.com/Artexis10/exomem/commit/97e7549819706ff85fd64b1251b6acb860f8ee4e))
* **ci:** raise the cross-platform cap over the true worst session ([#1071](https://github.com/Artexis10/exomem/issues/1071)) ([9ee485d](https://github.com/Artexis10/exomem/commit/9ee485df9f4f414387879e6fd36fdc752f8d974e))
* **hosted:** let a first provision answer "no retarget needed" ([#1080](https://github.com/Artexis10/exomem/issues/1080)) ([c4a1977](https://github.com/Artexis10/exomem/commit/c4a1977913424a253224a74a40d8c49e6a033fc1))
* **hosted:** re-mint an expired authorization bundle before the cell serves ([#1082](https://github.com/Artexis10/exomem/issues/1082)) ([fdc9ab4](https://github.com/Artexis10/exomem/commit/fdc9ab4df7651bffd9f3ede01a363b1d113b18d0))

## [0.71.0](https://github.com/Artexis10/exomem/compare/v0.70.0...v0.71.0) (2026-09-05)


### Features

* activate governed relation vocabulary and graph-native review ([#1074](https://github.com/Artexis10/exomem/issues/1074)) ([49772b5](https://github.com/Artexis10/exomem/commit/49772b51e11dd0e3496b9157a804f43da036de06))

## [0.70.0](https://github.com/Artexis10/exomem/compare/v0.69.1...v0.70.0) (2026-09-04)


### Features

* **recall:** serve governed recall from maintained indexes ([#1068](https://github.com/Artexis10/exomem/issues/1068)) ([6823cb6](https://github.com/Artexis10/exomem/commit/6823cb650ad6b3cc4b371361fe7355b63c625480))


### Bug Fixes

* **ci:** clear the measured cross-platform runtime, not a predicted one ([#769](https://github.com/Artexis10/exomem/issues/769)) ([940eb7d](https://github.com/Artexis10/exomem/commit/940eb7d04eac6920687123d9d0d0cfc75be187ba))
* find nvidia-smi where WSL actually puts it ([#1062](https://github.com/Artexis10/exomem/issues/1062)) ([454337c](https://github.com/Artexis10/exomem/commit/454337c8953dfce1cb836aa6269290bf2c065e05))
* **hosted:** name the provider conflict that fired ([#1065](https://github.com/Artexis10/exomem/issues/1065)) ([6a69bd9](https://github.com/Artexis10/exomem/commit/6a69bd9c5e5cc1618b8eb1ae87fbc132acd9c8db))
* **hosted:** remove an OAuth exchange the server always refuses, and make the bootstrap resumable ([#1066](https://github.com/Artexis10/exomem/issues/1066)) ([2122d4a](https://github.com/Artexis10/exomem/commit/2122d4adac619f87791d031eda7d60492949a85f))
* **platform:** refuse once where exomem has no held-filesystem backend ([#768](https://github.com/Artexis10/exomem/issues/768)) ([39f115c](https://github.com/Artexis10/exomem/commit/39f115c9e95e8bf994098bd15bb292850d7867d6))
* **recall:** preserve write custody during reconciliation ([#1072](https://github.com/Artexis10/exomem/issues/1072)) ([5520ce8](https://github.com/Artexis10/exomem/commit/5520ce8c1d73adada27ea5cf5d418e8ac0dcc489))
* reduce idle mutation-lock logging and media-store polling ([#1067](https://github.com/Artexis10/exomem/issues/1067)) ([41afa40](https://github.com/Artexis10/exomem/commit/41afa40c8c102f1d0a4ea7b70d16e4eed330a197))
* stop a disabled coordinator's status timeout blocking standalone readiness ([#1061](https://github.com/Artexis10/exomem/issues/1061)) ([5629f80](https://github.com/Artexis10/exomem/commit/5629f801464d74a26ed93d1de8b1fad09fdb02ff))

## [0.69.1](https://github.com/Artexis10/exomem/compare/v0.69.0...v0.69.1) (2026-09-04)


### Bug Fixes

* **acceptance:** measure the product, not the acceptance harness ([#1057](https://github.com/Artexis10/exomem/issues/1057)) ([5867999](https://github.com/Artexis10/exomem/commit/5867999904e44a423189714aab137b2608180f76))
* **graph:** stop a busy boundary latching the epoch that disables incremental repair ([#1059](https://github.com/Artexis10/exomem/issues/1059)) ([b71593a](https://github.com/Artexis10/exomem/commit/b71593a63b05fdfe94ee5c5a18592153368b6f8d))

## [0.69.0](https://github.com/Artexis10/exomem/compare/v0.68.3...v0.69.0) (2026-09-02)


### Features

* **writes:** acknowledge governed writes at durable commit behind EXOMEM_FAST_DURABLE_ACK ([#1051](https://github.com/Artexis10/exomem/issues/1051)) ([e4d42fe](https://github.com/Artexis10/exomem/commit/e4d42fe73a1a3e66cffebd932e820c9c672c25e9))


### Bug Fixes

* **hosted:** fail the operation on an immutable resource conflict ([#1054](https://github.com/Artexis10/exomem/issues/1054)) ([abb7a28](https://github.com/Artexis10/exomem/commit/abb7a281936361ae252a5d6099b3b48c0ce3cddc))
* **hosted:** let the fleet collector name its kubectl ([#1050](https://github.com/Artexis10/exomem/issues/1050)) ([76bf1f5](https://github.com/Artexis10/exomem/commit/76bf1f5efe1c258b3cbe0dd5d664e50b3ecce5ae))
* **hosted:** retarget failed immutable runtime forward ([#1043](https://github.com/Artexis10/exomem/issues/1043)) ([044eec2](https://github.com/Artexis10/exomem/commit/044eec2ffd5ecd476b3bb33e9d784d41dbc77868))

## [0.68.3](https://github.com/Artexis10/exomem/compare/v0.68.2...v0.68.3) (2026-09-02)


### Bug Fixes

* **hosted:** bind migration replay to target request ([#1041](https://github.com/Artexis10/exomem/issues/1041)) ([cb42f89](https://github.com/Artexis10/exomem/commit/cb42f890435ca1d246b2fd45d1bbda3e4f441599))
* **hosted:** complete retargeted provisions in place ([#1039](https://github.com/Artexis10/exomem/issues/1039)) ([a61519c](https://github.com/Artexis10/exomem/commit/a61519cefaceaaba2d4957fcc4c5be38d88a3b3b))
* **hosted:** replay stable security bootstrap for migration ([#1042](https://github.com/Artexis10/exomem/issues/1042)) ([5fd5e85](https://github.com/Artexis10/exomem/commit/5fd5e85a0f95a80b5eae75f062c20de59f2dfd8e))
* **hosted:** resume failed retarget migrations ([#1040](https://github.com/Artexis10/exomem/issues/1040)) ([46bf620](https://github.com/Artexis10/exomem/commit/46bf620c6e57458132e688a88dad3b8c7d727aac))
* **hosted:** retarget stranded provisions in place ([#1035](https://github.com/Artexis10/exomem/issues/1035)) ([0f239f0](https://github.com/Artexis10/exomem/commit/0f239f0317df83ac77b65f734812bf41f4967251))
* **hosted:** retarget v2 recovery operations ([#1038](https://github.com/Artexis10/exomem/issues/1038)) ([9e878e9](https://github.com/Artexis10/exomem/commit/9e878e92d1143492d4f8c33877847cc942aa9299))

## [0.68.2](https://github.com/Artexis10/exomem/compare/v0.68.1...v0.68.2) (2026-09-01)


### Bug Fixes

* **delegation:** isolate worker preflight state ([b66e4cb](https://github.com/Artexis10/exomem/commit/b66e4cb389bf8715db8fae1ab06ebdb8f110aa27))
* **deploy:** prove listener process-tree ownership ([#1025](https://github.com/Artexis10/exomem/issues/1025)) ([c8e17af](https://github.com/Artexis10/exomem/commit/c8e17af1f79240da3fd43e77cf3cad7bd43c0323))
* **hosted:** let recovery operator inspect pods ([#1032](https://github.com/Artexis10/exomem/issues/1032)) ([5a35ba0](https://github.com/Artexis10/exomem/commit/5a35ba0d73911f03c1d2457bb48a176945c7bb3b))
* **planning:** guide invalid kind and area ([e3fca5a](https://github.com/Artexis10/exomem/commit/e3fca5ae4d56886a0579980ddc4c8e3af79cfb08))
* **planning:** tolerate legacy updated metadata ([51133fa](https://github.com/Artexis10/exomem/commit/51133fa171f95619dd9f36d4218ef921c978fac8))
* **recall:** bound corpus context flight joins ([#1031](https://github.com/Artexis10/exomem/issues/1031)) ([c493c65](https://github.com/Artexis10/exomem/commit/c493c65b99413d5ce56212a36f36ae2507e4576e))
* **records:** close workflow dogfood mutation gaps ([#1033](https://github.com/Artexis10/exomem/issues/1033)) ([dc22c29](https://github.com/Artexis10/exomem/commit/dc22c29a5a4ad44fc0f18c1005e2611ddbb8cda3))
* **records:** recover creates and allow optional tables ([#1034](https://github.com/Artexis10/exomem/issues/1034)) ([3e56db9](https://github.com/Artexis10/exomem/commit/3e56db9ff0d1da9f3c4dfd541d3b3be44eae42cb))

## [0.68.1](https://github.com/Artexis10/exomem/compare/v0.68.0...v0.68.1) (2026-08-31)


### Bug Fixes

* **media:** bound host compute and repair Blackwell runtime ([#1022](https://github.com/Artexis10/exomem/issues/1022)) ([91b62c9](https://github.com/Artexis10/exomem/commit/91b62c97f745195aa67dc99713864c82bbd01815))


### Performance

* **recall:** reuse query vectors and batch frame collapse ([#1028](https://github.com/Artexis10/exomem/issues/1028)) ([7c01a56](https://github.com/Artexis10/exomem/commit/7c01a567348662cca1800f34b69db01408338e60))

## [0.68.0](https://github.com/Artexis10/exomem/compare/v0.67.1...v0.68.0) (2026-08-31)


### ⚠ BREAKING CHANGES

* **claims:** freeze stance verification off the write path ([#1009](https://github.com/Artexis10/exomem/issues/1009))

### Features

* add user-authored workflow contracts ([#1007](https://github.com/Artexis10/exomem/issues/1007)) ([42ad1dd](https://github.com/Artexis10/exomem/commit/42ad1ddb21020601ed154486ee965892212d5f4c))
* **claims:** admit multilingual frozen stance verifier ([#1016](https://github.com/Artexis10/exomem/issues/1016)) ([b47d77c](https://github.com/Artexis10/exomem/commit/b47d77c9926457032db085213c4a191fba2c3733))
* **claims:** freeze stance verification off the write path ([#1009](https://github.com/Artexis10/exomem/issues/1009)) ([64c71b0](https://github.com/Artexis10/exomem/commit/64c71b06de1c0e03f216dee72698e5e52b7b146a))
* **due-state:** carry the advisory block on the operation leaves ([#999](https://github.com/Artexis10/exomem/issues/999)) ([e3e8ed4](https://github.com/Artexis10/exomem/commit/e3e8ed48cd67437bbe9e03cea83797d82cd78406))
* **envelope:** add the delegation envelope ([#1005](https://github.com/Artexis10/exomem/issues/1005)) ([23a02e5](https://github.com/Artexis10/exomem/commit/23a02e5074f7184093d2784de23c4e29e2761da7))


### Bug Fixes

* **hosted:** authorize provisioner authorization session secret ([#992](https://github.com/Artexis10/exomem/issues/992)) ([37bb814](https://github.com/Artexis10/exomem/commit/37bb8148f7388d0be6987fad4c73c451d024229e))
* **hosted:** preserve private storage custody ([#1011](https://github.com/Artexis10/exomem/issues/1011)) ([e958a46](https://github.com/Artexis10/exomem/commit/e958a4639cd1c1849d922079a48cbc455c03ff71))
* **recall:** gate counted referent slots on pre-nominal qualifiers ([#1014](https://github.com/Artexis10/exomem/issues/1014)) ([d57ddf4](https://github.com/Artexis10/exomem/commit/d57ddf4d5ca7fc2932080b6cd56e3eb09269df7b))
* **runtime:** stop activation work before shutdown ([#1019](https://github.com/Artexis10/exomem/issues/1019)) ([72d427a](https://github.com/Artexis10/exomem/commit/72d427a760401a205ebad9b366a5e045ca8a47e4))
* **tests:** stabilize authorization media route coverage ([#1017](https://github.com/Artexis10/exomem/issues/1017)) ([5ec7031](https://github.com/Artexis10/exomem/commit/5ec7031e523526301dd646f87ac49d72cab854fa))

## [0.67.1](https://github.com/Artexis10/exomem/compare/v0.67.0...v0.67.1) (2026-08-30)


### Bug Fixes

* **hosted:** align provisioned namespace with authorization session contract ([#980](https://github.com/Artexis10/exomem/issues/980)) ([cfcb422](https://github.com/Artexis10/exomem/commit/cfcb422c4c370a3575949a109cab640f2d286757))
* **mutation-lock:** guard the contention deque against concurrent mutation ([#994](https://github.com/Artexis10/exomem/issues/994)) ([3cc5f58](https://github.com/Artexis10/exomem/commit/3cc5f58950ec547826925e15671c7433e9c8958e))
* **semantic:** preserve compiled destinations for exempt notes ([#991](https://github.com/Artexis10/exomem/issues/991)) ([6f4d99a](https://github.com/Artexis10/exomem/commit/6f4d99ae33b71e2da7932006a57710ba278d6a0c))
* **timings:** attribute the three stages that wrote no interval ([#990](https://github.com/Artexis10/exomem/issues/990)) ([307a213](https://github.com/Artexis10/exomem/commit/307a2131851591c524a7afffb0e6dc2c027cb38b))


### Performance

* **recall:** score then mask under an allowed-paths filter ([#989](https://github.com/Artexis10/exomem/issues/989)) ([206909a](https://github.com/Artexis10/exomem/commit/206909a432c6b2a6012afacf1b3b77475b9d1088))

## [0.67.0](https://github.com/Artexis10/exomem/compare/v0.66.0...v0.67.0) (2026-08-30)


### Features

* **audit:** add the entity recurrence sensor ([#961](https://github.com/Artexis10/exomem/issues/961)) ([d876c9e](https://github.com/Artexis10/exomem/commit/d876c9ebd8b8280fc0e6a6ec1cb89776304f7e34))
* **benchmarks:** record the founder acknowledgment of amendment sequence 3 ([#962](https://github.com/Artexis10/exomem/issues/962)) ([bc45ece](https://github.com/Artexis10/exomem/commit/bc45ece22a6efaf69d7e6407769b7474ba3313a2))
* **bootstrap:** trim compact and admit the destination-choice clause ([#959](https://github.com/Artexis10/exomem/issues/959)) ([8109094](https://github.com/Artexis10/exomem/commit/8109094d6a9ed7913d0a83d61978cab13557c122))


### Bug Fixes

* **hosted:** promote against the right profile and a sized review window ([#968](https://github.com/Artexis10/exomem/issues/968)) ([a81d505](https://github.com/Artexis10/exomem/commit/a81d505ef9300d6f11adbe6e8e1160162d04a7d4))
* **records:** preserve audit through readable migrations ([#969](https://github.com/Artexis10/exomem/issues/969)) ([046520f](https://github.com/Artexis10/exomem/commit/046520f519884b77e12a56f5cdbaf872e68c7843))

## [0.66.0](https://github.com/Artexis10/exomem/compare/v0.65.0...v0.66.0) (2026-08-29)


### Features

* **audit:** add the semantic scope-divergence sensor ([#953](https://github.com/Artexis10/exomem/issues/953)) ([0f72ef6](https://github.com/Artexis10/exomem/commit/0f72ef6b0ce55f67189e9475fcc82a602d1d81fd))
* **records:** surface observed field vocabulary on collection inspect ([#950](https://github.com/Artexis10/exomem/issues/950)) ([ebd87a3](https://github.com/Artexis10/exomem/commit/ebd87a3da7aaa09854f25ecaa5a974a2544f9c06))


### Bug Fixes

* **hosted:** keep parity artifacts release-synced ([#907](https://github.com/Artexis10/exomem/issues/907)) ([9bf3d80](https://github.com/Artexis10/exomem/commit/9bf3d8042aeda396fb84a71419fb298f6ae4c522))
* name the offending arguments in Planning and Records refusals ([#948](https://github.com/Artexis10/exomem/issues/948)) ([06efe92](https://github.com/Artexis10/exomem/commit/06efe929df25732aefe688c4e0100ebb3323d083))

## [0.65.0](https://github.com/Artexis10/exomem/compare/v0.64.2...v0.65.0) (2026-08-29)


### Features

* **governance:** harden governed consolidation ([#900](https://github.com/Artexis10/exomem/issues/900)) ([7c5a315](https://github.com/Artexis10/exomem/commit/7c5a315797340d89c07d74de6d61de9a1c0c3c9c))
* **state:** relocate machine-local state outside the vault ([#917](https://github.com/Artexis10/exomem/issues/917)) ([1f80041](https://github.com/Artexis10/exomem/commit/1f8004163901fbee92958fec4ec54ba167bce6d0))


### Bug Fixes

* **state:** admit provably-fresh deployments at the readiness gate ([#931](https://github.com/Artexis10/exomem/issues/931)) ([37093dc](https://github.com/Artexis10/exomem/commit/37093dc9f0a761d216fa2f5459ca0b89685d75cb))

## [0.64.2](https://github.com/Artexis10/exomem/compare/v0.64.1...v0.64.2) (2026-08-27)


### Bug Fixes

* **find:** bound the recall follower wait and name every refusal site ([#881](https://github.com/Artexis10/exomem/issues/881)) ([649132e](https://github.com/Artexis10/exomem/commit/649132ee9ceb35d54b6b5bc92929edc2407bf1b2))

## [0.64.1](https://github.com/Artexis10/exomem/compare/v0.64.0...v0.64.1) (2026-08-27)


### Bug Fixes

* **graph:** harden the recovery funnel and tolerate cold-registry recall ([#876](https://github.com/Artexis10/exomem/issues/876)) ([ddd4f42](https://github.com/Artexis10/exomem/commit/ddd4f42ad90c7034d1bf4d3a4befcec0a96364df))

## [0.64.0](https://github.com/Artexis10/exomem/compare/v0.63.1...v0.64.0) (2026-08-27)


### ⚠ BREAKING CHANGES

* require source capture and make structured items readable ([#852](https://github.com/Artexis10/exomem/issues/852))

### Features

* require source capture and make structured items readable ([#852](https://github.com/Artexis10/exomem/issues/852)) ([9b447b6](https://github.com/Artexis10/exomem/commit/9b447b6e63d95e0f5caed08d1514facd6c28127f))


### Bug Fixes

* **access:** fail closed on transient policy errors and bound graph startup ([#868](https://github.com/Artexis10/exomem/issues/868)) ([84838c0](https://github.com/Artexis10/exomem/commit/84838c0544f4cc3c8e458c4d3520afdfcae9c2ef))

## [0.63.1](https://github.com/Artexis10/exomem/compare/v0.63.0...v0.63.1) (2026-08-26)


### Bug Fixes

* **index:** accept durably covered warm-up deferrals in batch reports ([#850](https://github.com/Artexis10/exomem/issues/850)) ([95faf25](https://github.com/Artexis10/exomem/commit/95faf25f60e812b2882e5911b202263750fcad39))

## [0.63.0](https://github.com/Artexis10/exomem/compare/v0.62.0...v0.63.0) (2026-08-26)


### Features

* **governance:** complete graph writer successors ([#830](https://github.com/Artexis10/exomem/issues/830)) ([b530b99](https://github.com/Artexis10/exomem/commit/b530b99c7b1b5659a3d8c81ac42ffb57c60b4d08))
* **governance:** prepare graph measurement successors ([#821](https://github.com/Artexis10/exomem/issues/821)) ([a59ec49](https://github.com/Artexis10/exomem/commit/a59ec49e1d6214cf7f6619e93054c72038a81a82))
* **governance:** preserve projected video keyframes ([#818](https://github.com/Artexis10/exomem/issues/818)) ([3e64352](https://github.com/Artexis10/exomem/commit/3e64352539eb7726ea197ffa0e07f70acbf4b31a))
* **governance:** publish classified scene frames ([#817](https://github.com/Artexis10/exomem/issues/817)) ([6c2058e](https://github.com/Artexis10/exomem/commit/6c2058eebd5fb3da0c04e265aa7c062e4b87cb43))
* **governance:** publish CLIP measurement successors ([#819](https://github.com/Artexis10/exomem/issues/819)) ([dbfe8d0](https://github.com/Artexis10/exomem/commit/dbfe8d0b2dec428737f09f9ac0e02e76d6ccbf8d))
* **governance:** publish creation graph successors ([#823](https://github.com/Artexis10/exomem/issues/823)) ([cc91e0e](https://github.com/Artexis10/exomem/commit/cc91e0e1bfa8d6d020e07a5585bf47f80dacae11))
* **governance:** publish deletion graph successors ([#827](https://github.com/Artexis10/exomem/issues/827)) ([4c0d28a](https://github.com/Artexis10/exomem/commit/4c0d28a1f3e5962161d362feba78120b52425385))
* **governance:** publish governed binary capture ([#816](https://github.com/Artexis10/exomem/issues/816)) ([80ce6ef](https://github.com/Artexis10/exomem/commit/80ce6efa81e9fe52bd7fb67d9f43e0cd81a7d980))
* **governance:** publish media graph successors ([#828](https://github.com/Artexis10/exomem/issues/828)) ([e900877](https://github.com/Artexis10/exomem/commit/e9008772e75506f21c5cacc1b1f0b7b7a95d51fb))
* **governance:** publish move graph successors ([#824](https://github.com/Artexis10/exomem/issues/824)) ([9e344d3](https://github.com/Artexis10/exomem/commit/9e344d3afac22889a4d2a20807be5aa90425cc7f))
* **governance:** publish recovery graph successors ([#826](https://github.com/Artexis10/exomem/issues/826)) ([c8bb17d](https://github.com/Artexis10/exomem/commit/c8bb17d030d32c6b3ca93e5dd5e96544f71e4e69))
* **governance:** publish scene CLIP successors ([#820](https://github.com/Artexis10/exomem/issues/820)) ([a020c0b](https://github.com/Artexis10/exomem/commit/a020c0bec48b527b91a737245d356b332ef330b6))
* **governance:** publish semantic graph successors ([#822](https://github.com/Artexis10/exomem/issues/822)) ([74492ba](https://github.com/Artexis10/exomem/commit/74492ba2da2efc95ee8c085129988e998ab4d7db))
* **governance:** publish vector measurement successors ([#815](https://github.com/Artexis10/exomem/issues/815)) ([8f718af](https://github.com/Artexis10/exomem/commit/8f718afc6a5c6912da44c95f9ee01611deee9b3e))


### Bug Fixes

* **benchmarks:** preserve guest execution contracts ([#743](https://github.com/Artexis10/exomem/issues/743)) ([2d0190a](https://github.com/Artexis10/exomem/commit/2d0190a875623cca29f2199fc1cd79fa537652d2))
* **governance:** publish companion backfill catalog ([#813](https://github.com/Artexis10/exomem/issues/813)) ([0eb7ce9](https://github.com/Artexis10/exomem/commit/0eb7ce99113cd7e6abb2c6123dd6d8a86af5ab29))
* **governance:** publish directory trash membership ([#810](https://github.com/Artexis10/exomem/issues/810)) ([77a2c64](https://github.com/Artexis10/exomem/commit/77a2c64aab6f0098afd538fde5b1ad848e939818))
* **governance:** publish media sidecar catalog ([#814](https://github.com/Artexis10/exomem/issues/814)) ([367025c](https://github.com/Artexis10/exomem/commit/367025cbe9220836a2d7b5aa5168ff23b8308f61))
* **governance:** publish move catalog membership ([#808](https://github.com/Artexis10/exomem/issues/808)) ([b864885](https://github.com/Artexis10/exomem/commit/b8648854125d11d46578f19529a57b7120f49ff2))
* **governance:** publish recovery catalog membership ([#812](https://github.com/Artexis10/exomem/issues/812)) ([b50bab8](https://github.com/Artexis10/exomem/commit/b50bab87d9712a46e419201e804535117e316c06))
* **relations:** refuse invalid aliases, classify before truncating, and stop title headings swallowing pages ([#764](https://github.com/Artexis10/exomem/issues/764)) ([c3346c2](https://github.com/Artexis10/exomem/commit/c3346c2ac65cce4c59cfe0a0e7a20599c4b560e0))
* restore durable recall admission ([#811](https://github.com/Artexis10/exomem/issues/811)) ([ab335d3](https://github.com/Artexis10/exomem/commit/ab335d338d314ebee6df78ff92f9acc2829a4721))
* **retrieval:** prevent rebuild publication starvation and persist reconcile freshness durably ([#825](https://github.com/Artexis10/exomem/issues/825)) ([eb6ce61](https://github.com/Artexis10/exomem/commit/eb6ce61508c7695c6d0f251f9688bd41971d1232))
* **sources:** stage attached sources before taking the vault mutation lock ([#765](https://github.com/Artexis10/exomem/issues/765)) ([9dbe4f1](https://github.com/Artexis10/exomem/commit/9dbe4f1cbb60c8eccab97cfc3e51bbe9ba592f13))

## [0.62.0](https://github.com/Artexis10/exomem/compare/v0.61.1...v0.62.0) (2026-08-25)


### Features

* **governance:** bind v4 policy proposals to active authority ([#800](https://github.com/Artexis10/exomem/issues/800)) ([064fa3b](https://github.com/Artexis10/exomem/commit/064fa3bae5071b3ee0702c7efbf6983c2d0b79c2))
* **governance:** mirror reviewed v4 policy workspace ([#803](https://github.com/Artexis10/exomem/issues/803)) ([8217825](https://github.com/Artexis10/exomem/commit/8217825a0acc593e5de95c96bf10bb284641dcf4))
* **governance:** publish reviewed v4 policy authority ([#802](https://github.com/Artexis10/exomem/issues/802)) ([16fdf32](https://github.com/Artexis10/exomem/commit/16fdf3203f439cc6f1b558584bc78527a6543d8d))
* **governance:** publish semantic content batches ([#805](https://github.com/Artexis10/exomem/issues/805)) ([0ea0cb7](https://github.com/Artexis10/exomem/commit/0ea0cb7335a1e86e1b2cf75979eb4e2d00a57386))
* **governance:** publish semantic writes through v4 catalog ([#804](https://github.com/Artexis10/exomem/issues/804)) ([056d1aa](https://github.com/Artexis10/exomem/commit/056d1aad3833d48c91d674c43a02fa7ada7e7eb4))
* **governance:** publish trash through v4 catalog ([#807](https://github.com/Artexis10/exomem/issues/807)) ([1e10f05](https://github.com/Artexis10/exomem/commit/1e10f0563ee5610ce8eda2e111f8b5c2c5b7397b))


### Bug Fixes

* bound background deferred index repair ([#798](https://github.com/Artexis10/exomem/issues/798)) ([ee0f3ab](https://github.com/Artexis10/exomem/commit/ee0f3ab34328ec3cbaf55f3a5cecd3965f8451c3))
* preserve low-cap deferred fairness ([#801](https://github.com/Artexis10/exomem/issues/801)) ([3ceda58](https://github.com/Artexis10/exomem/commit/3ceda58608a318231449f199d7e78acc7788287f))
* refuse unbounded remote maintenance ([#797](https://github.com/Artexis10/exomem/issues/797)) ([d7dc55c](https://github.com/Artexis10/exomem/commit/d7dc55ce823f74ee7a64758f2d6283c7167dce21))

## [0.61.1](https://github.com/Artexis10/exomem/compare/v0.61.0...v0.61.1) (2026-08-25)


### Bug Fixes

* bind transport before startup warm ([#795](https://github.com/Artexis10/exomem/issues/795)) ([53cb58f](https://github.com/Artexis10/exomem/commit/53cb58fbaa58220433153c8e08dd3da44aa8c450))

## [0.61.0](https://github.com/Artexis10/exomem/compare/v0.60.1...v0.61.0) (2026-08-25)


### Features

* **governance:** certify CPU vector profile ([#792](https://github.com/Artexis10/exomem/issues/792)) ([ce1bc60](https://github.com/Artexis10/exomem/commit/ce1bc607fd9a446c2d12c2a30e993583361936c1))


### Bug Fixes

* bound startup retrieval admission ([#794](https://github.com/Artexis10/exomem/issues/794)) ([ca76818](https://github.com/Artexis10/exomem/commit/ca768183a10d048ef5898593734e17ff1b8a6f63))

## [0.60.1](https://github.com/Artexis10/exomem/compare/v0.60.0...v0.60.1) (2026-08-25)


### Bug Fixes

* **ci:** keep cross-platform matrix nightly ([#790](https://github.com/Artexis10/exomem/issues/790)) ([b4beee1](https://github.com/Artexis10/exomem/commit/b4beee10627e5c107c2fa2562534699558e56775))
* **runtime:** allow real-vault readiness snapshots ([#788](https://github.com/Artexis10/exomem/issues/788)) ([c60a61d](https://github.com/Artexis10/exomem/commit/c60a61d0e25ac1501a574085329f960eb42b9659))
* **runtime:** warm due state off interactive reads ([#791](https://github.com/Artexis10/exomem/issues/791)) ([a25ba2f](https://github.com/Artexis10/exomem/commit/a25ba2f960386426ff0066130a6f99b37a8522b4))

## [0.60.0](https://github.com/Artexis10/exomem/compare/v0.59.0...v0.60.0) (2026-08-24)


### Features

* **governance:** release projected retrieval paging ([#781](https://github.com/Artexis10/exomem/issues/781)) ([2530ae7](https://github.com/Artexis10/exomem/commit/2530ae7641bbfdceaf23111aef1271cb97c20321))


### Bug Fixes

* **hosted:** accept provider retention precision ([4f7adc3](https://github.com/Artexis10/exomem/commit/4f7adc30ef55974201d65a2a676f19f5b83359eb))
* **hosted:** rotate database backup credential ([#784](https://github.com/Artexis10/exomem/issues/784)) ([7fda7ba](https://github.com/Artexis10/exomem/commit/7fda7bac36b4eb7b0c90bd3f1ade9c788f1dc363))
* **hosted:** rotate provisioner database credential ([#786](https://github.com/Artexis10/exomem/issues/786)) ([c999ebe](https://github.com/Artexis10/exomem/commit/c999ebed23349297868bfc5ac6398440613d4d6d))
* **runtime:** bound startup graph coordination ([#776](https://github.com/Artexis10/exomem/issues/776)) ([57f725c](https://github.com/Artexis10/exomem/commit/57f725c1d89b38c40dd223cae52f81519032f8e1))

## [0.59.0](https://github.com/Artexis10/exomem/compare/v0.58.0...v0.59.0) (2026-08-24)


### Features

* **benchmarks:** file the lifecycle-routing replay family f27 as amendment sequence 3 ([#762](https://github.com/Artexis10/exomem/issues/762)) ([287b984](https://github.com/Artexis10/exomem/commit/287b984418ff3a02b26e05aafeb3bcbae255b27b))
* **entities:** vault-defined entity types via _Schema/entity-types.yaml ([5f28651](https://github.com/Artexis10/exomem/commit/5f286516fd7d970a5cca94bc35364afdefc0219e))
* **governance:** add projected timing gate foundation ([#749](https://github.com/Artexis10/exomem/issues/749)) ([a65dcd3](https://github.com/Artexis10/exomem/commit/a65dcd386ead1d1851abcf4129900574adf1ef85))
* **governance:** bind standalone custody attachment ([#772](https://github.com/Artexis10/exomem/issues/772)) ([328a8f9](https://github.com/Artexis10/exomem/commit/328a8f97890873266477cb7961dbd5ea1a64d212))
* **governance:** build projected retrieval foundation ([#748](https://github.com/Artexis10/exomem/issues/748)) ([4216b44](https://github.com/Artexis10/exomem/commit/4216b44f601cd6fe508fabd7a9eca27c7781f4ed))
* **governance:** gate projected retrieval release ([#771](https://github.com/Artexis10/exomem/issues/771)) ([4d50428](https://github.com/Artexis10/exomem/commit/4d50428daf0da60adc402a065de5631e538fb65d))
* **governance:** integrate projected retrieval lanes ([#753](https://github.com/Artexis10/exomem/issues/753)) ([abd9357](https://github.com/Artexis10/exomem/commit/abd93571fd12030c9f886a8a9841076e9b1dc505))
* **governance:** persist projected measurements ([#750](https://github.com/Artexis10/exomem/issues/750)) ([4a7a723](https://github.com/Artexis10/exomem/commit/4a7a72324502124639e1a4caacf581fde04fdd98))
* **governance:** preactivate projected measurements ([#751](https://github.com/Artexis10/exomem/issues/751)) ([e4d62e4](https://github.com/Artexis10/exomem/commit/e4d62e41cc56c27ae662e2bd0ce08786ffe3f483))
* **governance:** verify serving membership epochs ([#778](https://github.com/Artexis10/exomem/issues/778)) ([1a7f30e](https://github.com/Artexis10/exomem/commit/1a7f30e195ec6daaccca74b5084b942ff34cbc2f))
* **graph:** suggest epistemic relations from authored structure ([#756](https://github.com/Artexis10/exomem/issues/756)) ([1d9b52c](https://github.com/Artexis10/exomem/commit/1d9b52c95203be96643507b402f1c23c39645005))
* **hosted:** make the hosted agent surface the product surface minus recorded exclusions ([#767](https://github.com/Artexis10/exomem/issues/767)) ([2af0c8d](https://github.com/Artexis10/exomem/commit/2af0c8df43fe1507561319147e98ac7bd58500c7))
* **lifecycle:** route lifecycle consequences without nudges ([#758](https://github.com/Artexis10/exomem/issues/758)) ([9c66a24](https://github.com/Artexis10/exomem/commit/9c66a24ec5d029f94efcc9341b9f4db1db2e7f0d))
* **planning:** flag plans premised on superseded knowledge ([#757](https://github.com/Artexis10/exomem/issues/757)) ([bda487e](https://github.com/Artexis10/exomem/commit/bda487e8558470eeb3134e7e32dd31c1d46b0217))
* **recall:** resolve vague entity referents from the registry and the typed graph ([bd8aa5b](https://github.com/Artexis10/exomem/commit/bd8aa5b1bcdba0d1d887f228382ffa576846979a))
* **review:** govern signal families, capture triage metrics and scale the review state ([#755](https://github.com/Artexis10/exomem/issues/755)) ([e41c396](https://github.com/Artexis10/exomem/commit/e41c396d4f74c79f0df07f70113e06b8349820bc))
* **sources:** capture attached files as Sources, by intent rather than transport ([#760](https://github.com/Artexis10/exomem/issues/760)) ([21fe9cb](https://github.com/Artexis10/exomem/commit/21fe9cb7539c446f1f196b05e41914c19285645a))


### Bug Fixes

* **governance:** accept canonical private Windows custody DACL ([#773](https://github.com/Artexis10/exomem/issues/773)) ([2193361](https://github.com/Artexis10/exomem/commit/219336199af8bc55fb41d2ab0afe7776cf207d8c))
* **governance:** guard projected serving release ([#774](https://github.com/Artexis10/exomem/issues/774)) ([9d15f64](https://github.com/Artexis10/exomem/commit/9d15f648675de500b5606b982d6002f558aab45d))
* **governance:** harden standalone custody bootstrap ([#775](https://github.com/Artexis10/exomem/issues/775)) ([99eec04](https://github.com/Artexis10/exomem/commit/99eec047a33f8ae1572218e3f38018f2244cf963))
* **governance:** project session grants across content routes ([#741](https://github.com/Artexis10/exomem/issues/741)) ([60352ee](https://github.com/Artexis10/exomem/commit/60352eec92d0ff48c691aeaec825b43990efdae1))
* **governance:** restore Windows session custody ([#745](https://github.com/Artexis10/exomem/issues/745)) ([b82322b](https://github.com/Artexis10/exomem/commit/b82322bcd179687502fb1b120f6f8a947e5d214f))
* **hosted:** fail closed on reviewer lock drift ([#747](https://github.com/Artexis10/exomem/issues/747)) ([d4bbe01](https://github.com/Artexis10/exomem/commit/d4bbe010fecee221d26d8aeca80ff85bd1c8d46b))
* **hosted:** seed reviewer fixture before credentials ([#777](https://github.com/Artexis10/exomem/issues/777)) ([a57cc1e](https://github.com/Artexis10/exomem/commit/a57cc1ee50c77b7b9a5441db30731f17d798a3da))

## [0.58.0](https://github.com/Artexis10/exomem/compare/v0.57.2...v0.58.0) (2026-08-22)


### Features

* **governance:** add schema v4 session authority ([#734](https://github.com/Artexis10/exomem/issues/734)) ([b9eaefe](https://github.com/Artexis10/exomem/commit/b9eaefe61caa74312994bdc28b008dee7eb985f3))
* **governance:** backfill legacy companions ([#724](https://github.com/Artexis10/exomem/issues/724)) ([3a3aea3](https://github.com/Artexis10/exomem/commit/3a3aea3ad2c21f264dde67dd6df5cee45afe8a37))
* **governance:** bind authorization credential verifiers ([#728](https://github.com/Artexis10/exomem/issues/728)) ([766b169](https://github.com/Artexis10/exomem/commit/766b169a14f55c350edf0bede6bfcd2ebdd8f0c6))
* **governance:** bind session authority at transport ([#737](https://github.com/Artexis10/exomem/issues/737)) ([273dadc](https://github.com/Artexis10/exomem/commit/273dadc981229084f235382c0287fd0bca9e5414))
* **governance:** load external authorization custody ([#732](https://github.com/Artexis10/exomem/issues/732)) ([628a30f](https://github.com/Artexis10/exomem/commit/628a30f437b6b06b6e2242cd8a9076e5535bf399))
* **governance:** publish active policy and catalog tuples ([#740](https://github.com/Artexis10/exomem/issues/740)) ([e61c2fe](https://github.com/Artexis10/exomem/commit/e61c2fef0a74dd2273f5c60b4e31efd642b0346f))
* **memory:** surface due-state counts on writes, recall and bootstrap ([#725](https://github.com/Artexis10/exomem/issues/725)) ([427253b](https://github.com/Artexis10/exomem/commit/427253b6b30406c3f663f8640bf176e27358c083))


### Bug Fixes

* **governance:** bind non-markdown companions ([#723](https://github.com/Artexis10/exomem/issues/723)) ([31b1b6e](https://github.com/Artexis10/exomem/commit/31b1b6e34f92f0ccafe32bfcb476f44144f163ae))
* **governance:** bind prospective policy compilation ([#729](https://github.com/Artexis10/exomem/issues/729)) ([8ecdf88](https://github.com/Artexis10/exomem/commit/8ecdf88c0175d48c2e2c64b071661be69abb2ded))
* **governance:** enforce reserved state paths atomically ([#739](https://github.com/Artexis10/exomem/issues/739)) ([0af030e](https://github.com/Artexis10/exomem/commit/0af030e0b43dac1c2f231ef50ae72d220ed7fc7a))
* **governance:** gate structured direct reads ([#731](https://github.com/Artexis10/exomem/issues/731)) ([074160a](https://github.com/Artexis10/exomem/commit/074160a9ec88f986d12cb22b2a3a2f097fc46240))
* **governance:** preflight structured reads ([#727](https://github.com/Artexis10/exomem/issues/727)) ([4161628](https://github.com/Artexis10/exomem/commit/4161628e0edf24a1e85ac4d13e3436156983d976))
* **governance:** project direct reads at release level ([#730](https://github.com/Artexis10/exomem/issues/730)) ([9e546df](https://github.com/Artexis10/exomem/commit/9e546df4fe3092d95ef1d7e2a6a8c6eae726bf44))
* **governance:** reserve internal state paths ([6587ad8](https://github.com/Artexis10/exomem/commit/6587ad8c7b9f5282d196d0273f393ed5dc7c7161))
* **hosted:** harden runtime upgrade safety ([f7170ff](https://github.com/Artexis10/exomem/commit/f7170ff6fe7e8f6aca62e604eac221f4e5a648eb))
* **hosted:** reconcile terminal runtime history ([#736](https://github.com/Artexis10/exomem/issues/736)) ([c4cfd28](https://github.com/Artexis10/exomem/commit/c4cfd284c7f326d4b3153e26879cbe46a1e08cc5))
* **hosted:** release runtime 0.57.2 safely ([3195758](https://github.com/Artexis10/exomem/commit/3195758897c000101ca29ef4c0beb1891994e0b4))
* **ops:** stop the deploy floating every transitive to latest ([#720](https://github.com/Artexis10/exomem/issues/720)) ([8d1457d](https://github.com/Artexis10/exomem/commit/8d1457d1d3bc5a4fe2a46f3d8d9c78bb29b779c0))

## [0.57.2](https://github.com/Artexis10/exomem/compare/v0.57.1...v0.57.2) (2026-08-21)


### Bug Fixes

* **ci:** floor the O(N) scaling bounds so a faster small corpus cannot fail the build ([#719](https://github.com/Artexis10/exomem/issues/719)) ([7eb65e0](https://github.com/Artexis10/exomem/commit/7eb65e0f5c7719531880f655efde8a381799778e))
* **governance:** add held filesystem substrate ([#715](https://github.com/Artexis10/exomem/issues/715)) ([2d40a8b](https://github.com/Artexis10/exomem/commit/2d40a8b2b6c7e04933d4a0460149f5dadecef19d))


### Performance

* **recall:** stop loading the whole candidate set to rank ten results ([#718](https://github.com/Artexis10/exomem/issues/718)) ([2a749c8](https://github.com/Artexis10/exomem/commit/2a749c843dfbaeaecb54960e5adc3eb9e3fc91fd))

## [0.57.1](https://github.com/Artexis10/exomem/compare/v0.57.0...v0.57.1) (2026-08-20)


### Bug Fixes

* **benchmarks:** bound guest service residency so a run cannot OOM the host ([#713](https://github.com/Artexis10/exomem/issues/713)) ([4d8530f](https://github.com/Artexis10/exomem/commit/4d8530f6f55601adb7a752b0ee6fd8319bbbd3bc))


### Performance

* **recall:** stop re-resolving the vault root once per ranking candidate ([#712](https://github.com/Artexis10/exomem/issues/712)) ([a1c7fac](https://github.com/Artexis10/exomem/commit/a1c7face11c069c433ff31a7072a322346fb0187))

## [0.57.0](https://github.com/Artexis10/exomem/compare/v0.56.0...v0.57.0) (2026-08-20)


### Features

* **graph:** make the unclassified fan-out incompleteness explain itself ([#632](https://github.com/Artexis10/exomem/issues/632)) ([9bd736c](https://github.com/Artexis10/exomem/commit/9bd736cd7fc74f2e4171c889d8bc2534f6b5f169))
* **graph:** re-arm a rebuild that stopped, not just a queue that stalled ([#634](https://github.com/Artexis10/exomem/issues/634)) ([4026d35](https://github.com/Artexis10/exomem/commit/4026d351154c15ccabd108b0ff11e0b273f46f4a))
* **hooks:** uninstall what install-hook wired, yadm sources included ([#656](https://github.com/Artexis10/exomem/issues/656)) ([4df95d5](https://github.com/Artexis10/exomem/commit/4df95d5544638238df1a929dac750b6f9684dc0d))
* **hosted:** widen the hosted profile to the full epistemic loop ([#572](https://github.com/Artexis10/exomem/issues/572)) ([a69af72](https://github.com/Artexis10/exomem/commit/a69af72dc49091bbfed39c654ca084859ff15d23))
* **ops:** let the origin notice it is answering probes and nothing else ([#698](https://github.com/Artexis10/exomem/issues/698)) ([5cc8a08](https://github.com/Artexis10/exomem/commit/5cc8a08024bae03e18db30635361629948db35f6))
* **vault:** let a vault name its files the way a human reads them ([#687](https://github.com/Artexis10/exomem/issues/687)) ([702340c](https://github.com/Artexis10/exomem/commit/702340ccb4b27408ba331152a87bcc9d3f83699a))
* **vault:** move the shipped contract out of the note namespace ([#688](https://github.com/Artexis10/exomem/issues/688)) ([2c091d8](https://github.com/Artexis10/exomem/commit/2c091d88b1eb7efeea2fd87e68b18cd622deca52))


### Bug Fixes

* **benchmarks:** give the guest lane the manifest lineage rule ([#691](https://github.com/Artexis10/exomem/issues/691)) ([5a9e8ce](https://github.com/Artexis10/exomem/commit/5a9e8ceec1e3c3b2a35004d10cd879b4ff8e61d4))
* **benchmarks:** scan the public export for what a value is, not just its bytes ([#701](https://github.com/Artexis10/exomem/issues/701)) ([9dc7c27](https://github.com/Artexis10/exomem/commit/9dc7c27d2abbb68fd2522b30a6b7b3967b91b3bf))
* **census:** answer the read window the way the stat window already answers ([#670](https://github.com/Artexis10/exomem/issues/670)) ([25c1678](https://github.com/Artexis10/exomem/commit/25c1678be1fa52f913ef2ddebe68e4b40badbddc))
* **census:** filter the corpus census before the stat, not after ([#648](https://github.com/Artexis10/exomem/issues/648)) ([354ab18](https://github.com/Artexis10/exomem/commit/354ab1890343bc1d8560f83b224080254d35bb5c))
* **checkpoint:** let a bounded prune slice do at least one unit of work ([#706](https://github.com/Artexis10/exomem/issues/706)) ([175ffc8](https://github.com/Artexis10/exomem/commit/175ffc833bfe5ad183d0cb6604491917973654e1))
* **ci:** give the contention tests a hold/observe shape instead of tight literals ([#702](https://github.com/Artexis10/exomem/issues/702)) ([4a49689](https://github.com/Artexis10/exomem/commit/4a49689d7685cb55e164a6d76c2d5fced94ac96d))
* **ci:** make the Windows cross-platform shard report its results ([#638](https://github.com/Artexis10/exomem/issues/638)) ([979825b](https://github.com/Artexis10/exomem/commit/979825be4d4a56c3fee09c9bfc67614613187685))
* **ci:** make Windows refusals name what they observed, and stop timing a cancel ([#693](https://github.com/Artexis10/exomem/issues/693)) ([f6022ec](https://github.com/Artexis10/exomem/commit/f6022ec018f45d61baa07fef03ab209d59a69d53))
* **ci:** stop the cross-platform lane and the write-latency gate asserting a fast runner ([#689](https://github.com/Artexis10/exomem/issues/689)) ([52ab550](https://github.com/Artexis10/exomem/commit/52ab550d043b640e50441003f1b430e5cf59813b))
* **codex:** stop handing lane workers a sandbox that cannot run the tests ([#700](https://github.com/Artexis10/exomem/issues/700)) ([779d842](https://github.com/Artexis10/exomem/commit/779d842122e1e539fdc9ef3d9771c2bf667216b2))
* **collections:** stop a letterless audit head being read back as an integer ([#707](https://github.com/Artexis10/exomem/issues/707)) ([122c2a0](https://github.com/Artexis10/exomem/commit/122c2a089135d32889e2a6f2863f6b656fde1b2e))
* **doctor:** recommend a lever the reader can actually pull ([#679](https://github.com/Artexis10/exomem/issues/679)) ([4b0a132](https://github.com/Artexis10/exomem/commit/4b0a1328741f31d8df69189f7201d134fab5c852))
* **doctor:** run the process census on Windows, where the report came from ([#685](https://github.com/Artexis10/exomem/issues/685)) ([babcfa4](https://github.com/Artexis10/exomem/commit/babcfa4302702a8173f2f79809f66ce15966a638))
* **doctor:** stop sending people after a public hostname they no longer need ([#696](https://github.com/Artexis10/exomem/issues/696)) ([68a08be](https://github.com/Artexis10/exomem/commit/68a08bebb69ae100f55283f08ec26fd1c414e1ea))
* **e2e:** publish the server's own log instead of deleting it on failure ([#625](https://github.com/Artexis10/exomem/issues/625)) ([880cd16](https://github.com/Artexis10/exomem/commit/880cd1661b70be107b58d9820c8cd12f9fb8b849))
* **e2e:** report the graph's own state when convergence times out ([#620](https://github.com/Artexis10/exomem/issues/620)) ([5f7d2f9](https://github.com/Artexis10/exomem/commit/5f7d2f9f71a75f2bedb1a189d47e94dc87720197))
* **edge:** make a standalone origin representable and name the gate that refused ([#672](https://github.com/Artexis10/exomem/issues/672)) ([95bcd61](https://github.com/Artexis10/exomem/commit/95bcd6116ddcff5ecf900444cf6f9e9a41dd8292))
* **egress:** resolve a reference to the page it names, not to the spelling it used ([#644](https://github.com/Artexis10/exomem/issues/644)) ([fe06036](https://github.com/Artexis10/exomem/commit/fe06036b549495d206e96a08babec4fb7d75e7de))
* **governance:** make durable governance writes work on Windows ([#639](https://github.com/Artexis10/exomem/issues/639)) ([ab2d7b6](https://github.com/Artexis10/exomem/commit/ab2d7b64611d35a8c49d33122fcd968472c151fe))
* **graph:** escalate the lineage advice for every classified failure, not one ([#654](https://github.com/Artexis10/exomem/issues/654)) ([fff26f1](https://github.com/Artexis10/exomem/commit/fff26f1362be6a76476db07d9bee38d3fa0e3b62))
* **graph:** make a graph that will not converge say why ([#653](https://github.com/Artexis10/exomem/issues/653)) ([8d620cb](https://github.com/Artexis10/exomem/commit/8d620cb9cc5921c6d3a295cb4d6dcf7352e4fed4))
* **hosted:** make the promotion harness survive its own window ([#686](https://github.com/Artexis10/exomem/issues/686)) ([3a7c80a](https://github.com/Artexis10/exomem/commit/3a7c80a375a5e4bbd5fda9f3f3790b61387e2a94))
* **lease:** tell a missing coordinator contract from a coordinator that is down ([#674](https://github.com/Artexis10/exomem/issues/674)) ([2980d93](https://github.com/Artexis10/exomem/commit/2980d93b453e446ff39985cfb8c5cb7c7eac6700))
* **lexstore:** key the store cache on the same path repair state keys on ([#709](https://github.com/Artexis10/exomem/issues/709)) ([3ae744f](https://github.com/Artexis10/exomem/commit/3ae744f150becdef33ab1cd45b1e7a3a5ec9ca9a))
* **lexstore:** stop a background repair being charged to a declining publish ([#703](https://github.com/Artexis10/exomem/issues/703)) ([3c02266](https://github.com/Artexis10/exomem/commit/3c022660dbaff4acef9e2431f8fdf1c88972c865))
* **nudge:** give supersession a route from the hook that drives captures ([#669](https://github.com/Artexis10/exomem/issues/669)) ([f36e920](https://github.com/Artexis10/exomem/commit/f36e9208c7871a6e22f5f770851f3f8a0e199840))
* **platform:** decode captured subprocess output as UTF-8, not the code page ([#645](https://github.com/Artexis10/exomem/issues/645)) ([dbed9b3](https://github.com/Artexis10/exomem/commit/dbed9b35a1d4ba80af56463c5ad02f14e537f4b4))
* **platform:** encode the machine-wide-base constraint instead of exemplifying it ([#646](https://github.com/Artexis10/exomem/issues/646)) ([e596471](https://github.com/Artexis10/exomem/commit/e59647108e4e52b129a7e12a75e67f6de58ba8d5))
* **platform:** repair the Windows and macOS defects behind the cross-platform failures ([#642](https://github.com/Artexis10/exomem/issues/642)) ([42c9495](https://github.com/Artexis10/exomem/commit/42c94959ced7b41dd994e8827581728c4b681edb))
* **recall:** a sidecar that could not check is not a sidecar that found nothing ([#682](https://github.com/Artexis10/exomem/issues/682)) ([ce03fd3](https://github.com/Artexis10/exomem/commit/ce03fd3d7524fc25b5030dd81eda51d93b74e715))
* **records:** decide the splice newline per span, and refuse a splice that loses a field ([#643](https://github.com/Artexis10/exomem/issues/643)) ([a8ed25f](https://github.com/Artexis10/exomem/commit/a8ed25fd980ad46aad325ff9719e0c1494a5b241))
* **scripts:** reclaim tool scratch roots instead of suppressing the failure ([#652](https://github.com/Artexis10/exomem/issues/652)) ([99f3c33](https://github.com/Artexis10/exomem/commit/99f3c33c609af0da8b701d4d46cabee0848b0a58))
* **startup:** stop the import of a command module needing a home directory ([#666](https://github.com/Artexis10/exomem/issues/666)) ([13fc4e6](https://github.com/Artexis10/exomem/commit/13fc4e696296a9231fd3cfcadf062c380eb9cfd1))
* **tests:** assert the mutator is unblocked, not that it is fast ([#633](https://github.com/Artexis10/exomem/issues/633)) ([6faa469](https://github.com/Artexis10/exomem/commit/6faa46965008103bbe5965ed3333fae19b57c5d9))
* **tests:** compare recorded provenance against the source that produced it ([#683](https://github.com/Artexis10/exomem/issues/683)) ([c65b7c7](https://github.com/Artexis10/exomem/commit/c65b7c70e410b1b7590465415cda13786cd07e20))
* **tests:** declare the epistemic harness's openat requirement ([#640](https://github.com/Artexis10/exomem/issues/640)) ([22ad3ff](https://github.com/Artexis10/exomem/commit/22ad3ff0b0f52deeab7c64a35ee3ebe4f3732e0d))
* **tests:** declare what the Linux-only benchmark harnesses require ([#631](https://github.com/Artexis10/exomem/issues/631)) ([08a5b74](https://github.com/Artexis10/exomem/commit/08a5b74f6cb9b7c4efc7abb24a4c1474a5254ace))
* **tests:** gate the contract harness on a trust anchor Windows cannot have ([#636](https://github.com/Artexis10/exomem/issues/636)) ([12793b5](https://github.com/Artexis10/exomem/commit/12793b5446eeb8d817122ca375a636f04f6357ec))
* **tests:** key the vault snapshot by posix path so Windows can read it back ([#675](https://github.com/Artexis10/exomem/issues/675)) ([bc443c2](https://github.com/Artexis10/exomem/commit/bc443c2597f06f0468a0bb069d5799200392c7da))
* **tests:** run the rotation gate through sys.executable and declare POSIX ops ([#641](https://github.com/Artexis10/exomem/issues/641)) ([7668473](https://github.com/Artexis10/exomem/commit/7668473d9a8d7096e8df6997f8daee9afe4eb8e7))
* **tests:** stop the DNS-bound test racing its own 10ms budget ([#684](https://github.com/Artexis10/exomem/issues/684)) ([8ca2a78](https://github.com/Artexis10/exomem/commit/8ca2a78f8deb9003534e1831bcd5993b9d319f6b))
* **tests:** stop the suite reading whatever vault the shell points at ([#678](https://github.com/Artexis10/exomem/issues/678)) ([8387837](https://github.com/Artexis10/exomem/commit/83878370e77d4f9042f942c525bb5522f218eae4))
* **windows:** accept the owner Windows gives a directory an admin created ([#637](https://github.com/Artexis10/exomem/issues/637)) ([277767b](https://github.com/Artexis10/exomem/commit/277767b93c9becd10084a29f6bb6bce473f2fe93))
* **windows:** close the last four cross-platform failures ([#668](https://github.com/Artexis10/exomem/issues/668)) ([5c4b674](https://github.com/Artexis10/exomem/commit/5c4b6743609f7fb9392401157004de55d79a15e0))
* **windows:** tighten an inherited private DACL instead of refusing it ([#658](https://github.com/Artexis10/exomem/issues/658)) ([475319e](https://github.com/Artexis10/exomem/commit/475319eb7217832be146879897dcc6ce44838e8e))


### Performance

* **bm25:** repair the corpus from the change delta instead of rebuilding it whole ([#692](https://github.com/Artexis10/exomem/issues/692)) ([8793f87](https://github.com/Artexis10/exomem/commit/8793f8767ab44ac4480fed048d39c105a0f92ac4))
* **corpus:** bound the populate-on-miss a writer pays for ([#671](https://github.com/Artexis10/exomem/issues/671)) ([4fc7c5e](https://github.com/Artexis10/exomem/commit/4fc7c5ea6cd96d3bf0a21defcc0ba86c91e79b4a))
* **find:** give the keyword candidate lane the bound every other lane has ([#655](https://github.com/Artexis10/exomem/issues/655)) ([1ecfd32](https://github.com/Artexis10/exomem/commit/1ecfd32735687a1c20609f1043d915a348d5c61d))
* **find:** let a repeated query survive a write that cannot have changed its answer ([#695](https://github.com/Artexis10/exomem/issues/695)) ([68c1631](https://github.com/Artexis10/exomem/commit/68c16315ed4d2f72ecc7b03cd6caa4c33315c901))
* **lexstore:** replay a bounded recall delta before declining the keyword lane ([#694](https://github.com/Artexis10/exomem/issues/694)) ([eb7daa7](https://github.com/Artexis10/exomem/commit/eb7daa784e6e7b7f2b6de671aea2660ded33b500))
* **lexstore:** retry the page a contended upsert deferred, not the corpus ([#680](https://github.com/Artexis10/exomem/issues/680)) ([e80f73b](https://github.com/Artexis10/exomem/commit/e80f73b04d346522401f6dd9bb46382edf4d6b13))
* **recall:** build the cold resolver from the lexical sidecar instead of the vault ([#708](https://github.com/Artexis10/exomem/issues/708)) ([f1b022e](https://github.com/Artexis10/exomem/commit/f1b022e0e10d3b3afbbee926de3e9caf831823ed))
* **recall:** stop rebuilding the projected resolver on a reader's thread ([#677](https://github.com/Artexis10/exomem/issues/677)) ([e097e4e](https://github.com/Artexis10/exomem/commit/e097e4e62fc08a34b45fee36e98413cda1643ded))
* **recall:** stop the idle reaper throwing away the recall resolver ([#690](https://github.com/Artexis10/exomem/issues/690)) ([06ec4bd](https://github.com/Artexis10/exomem/commit/06ec4bd914183242342f98a7ec89bd482af73b0d))

## [0.56.0](https://github.com/Artexis10/exomem/compare/v0.55.0...v0.56.0) (2026-08-18)


### Features

* **graph:** own the schedule that settles queued graph repair ([#630](https://github.com/Artexis10/exomem/issues/630)) ([6f446ee](https://github.com/Artexis10/exomem/commit/6f446eea529eb2b0f2223f52a26abe4726509786))
* **observability:** record where a call's time went, not just how much ([#621](https://github.com/Artexis10/exomem/issues/621)) ([fc20140](https://github.com/Artexis10/exomem/commit/fc20140bd486021fe8137ddcd8a772260640f3a6))
* **sources:** let a captured source's classification be corrected ([#624](https://github.com/Artexis10/exomem/issues/624)) ([01b7439](https://github.com/Artexis10/exomem/commit/01b7439897d86587c447ebeb8f4b62b0a42c6ad7))


### Bug Fixes

* **doctor:** name the command that actually reclaims rebuild temporaries ([#617](https://github.com/Artexis10/exomem/issues/617)) ([876eac1](https://github.com/Artexis10/exomem/commit/876eac18c2df885a6e97e077ba285c159d54b3fa))
* **privacy:** teach the public-artifact gate to recognise Windows account SIDs ([#622](https://github.com/Artexis10/exomem/issues/622)) ([dea8b03](https://github.com/Artexis10/exomem/commit/dea8b030924edb53ed3981f728d99a5ac8b29df4))
* **tests:** give the idempotency store a directory it owns ([#628](https://github.com/Artexis10/exomem/issues/628)) ([5770eb6](https://github.com/Artexis10/exomem/commit/5770eb69952856856e463f85b06f31cf2818dbc4))
* **tests:** report a POSIX-only hosted API as a skip on Windows ([#629](https://github.com/Artexis10/exomem/issues/629)) ([833001a](https://github.com/Artexis10/exomem/commit/833001abe224c175971f5a7f6c4128b65e9ab67a))
* **tests:** report an absent proc-fd custody capability instead of failing on it ([#626](https://github.com/Artexis10/exomem/issues/626)) ([5b0181f](https://github.com/Artexis10/exomem/commit/5b0181f2d3772833a7c99c36fdddfad5765472bf))
* **windows:** accept the DACL Windows writes, and make a rejected one say what it saw ([#618](https://github.com/Artexis10/exomem/issues/618)) ([8bafd5c](https://github.com/Artexis10/exomem/commit/8bafd5cdbac8410968a2ba5c5b6bc96f385ccf8b))

## [0.55.0](https://github.com/Artexis10/exomem/compare/v0.54.1...v0.55.0) (2026-08-18)


### Features

* **hosted:** promote the deployment lock to 0.54.1 and admit 0.50.0 as legacy ([#611](https://github.com/Artexis10/exomem/issues/611)) ([f626e63](https://github.com/Artexis10/exomem/commit/f626e63243e6870391fbfc1b3278f8f04aae0c21))
* **memory:** count an executed method's outcome as a stepping stone ([#607](https://github.com/Artexis10/exomem/issues/607)) ([ce48260](https://github.com/Artexis10/exomem/commit/ce482601e4cbb5ef2c7766999b87f405c2148c08))
* **observability:** record every MCP call in a hash-chained ledger ([#614](https://github.com/Artexis10/exomem/issues/614)) ([abc97d3](https://github.com/Artexis10/exomem/commit/abc97d35893531fc69314490b1796820c14d8b97))
* **sources:** open the source taxonomy and derive the path from it ([#608](https://github.com/Artexis10/exomem/issues/608)) ([fd25d9e](https://github.com/Artexis10/exomem/commit/fd25d9e0dbbafb4c96ac900c6c12ebe10081a00a))
* **write-path:** suppress dismissed write advisories by fingerprint ([#585](https://github.com/Artexis10/exomem/issues/585)) ([42b9526](https://github.com/Artexis10/exomem/commit/42b95263f2f48d5c278e46bc18a2dad456d020f3))


### Bug Fixes

* **bootstrap:** keep one compact byte budget, in the file that explains it ([#615](https://github.com/Artexis10/exomem/issues/615)) ([e39b254](https://github.com/Artexis10/exomem/commit/e39b2548397e73df140df197f61d8b354725eb08))
* **openspec:** drop the absolute local path that reddened package build ([#609](https://github.com/Artexis10/exomem/issues/609)) ([b0e2812](https://github.com/Artexis10/exomem/commit/b0e281228bd506b88da4ed7252b501690b5022b8))
* **write-path:** let a structural suggestion resolve when its material gets a home ([#606](https://github.com/Artexis10/exomem/issues/606)) ([97c3ab3](https://github.com/Artexis10/exomem/commit/97c3ab388845897dca37e1330681eb8957b40639))

## [0.54.1](https://github.com/Artexis10/exomem/compare/v0.54.0...v0.54.1) (2026-08-17)


### Bug Fixes

* **graph:** stop interactive writes waiting on a full-corpus rebuild ([#591](https://github.com/Artexis10/exomem/issues/591)) ([d320357](https://github.com/Artexis10/exomem/commit/d3203575d71047337a0c2636803156254fe9f4c4))
* **hosted:** give a fresh cell ownership of the scaffold provisioning wrote for it ([#603](https://github.com/Artexis10/exomem/issues/603)) ([74d2000](https://github.com/Artexis10/exomem/commit/74d2000b3c23a90a1c829f56a243440378e43dfd))

## [0.54.0](https://github.com/Artexis10/exomem/compare/v0.53.0...v0.54.0) (2026-08-17)


### Features

* **hosted:** rescue the promotion harness and fix the OpenAI sibling identity ([#595](https://github.com/Artexis10/exomem/issues/595)) ([27c8912](https://github.com/Artexis10/exomem/commit/27c891289e496e98bdde13a0441e37b57f35c3d2))


### Bug Fixes

* **hosted:** carry remediation across the hosted refusal boundary ([#593](https://github.com/Artexis10/exomem/issues/593)) ([8c9d158](https://github.com/Artexis10/exomem/commit/8c9d158c0f15f4b19cea988d9bd3841b0bd6257a))

## [0.53.0](https://github.com/Artexis10/exomem/compare/v0.52.3...v0.53.0) (2026-08-16)


### Features

* **benchmarks:** file the no-nudge bench families f20-f26 as amendment sequence 2 ([#590](https://github.com/Artexis10/exomem/issues/590)) ([290a534](https://github.com/Artexis10/exomem/commit/290a53479345202c27fe9aa8fab1b8c2081f33f1))
* **memory:** teach the epistemic contract in the bootstrap payload ([#554](https://github.com/Artexis10/exomem/issues/554)) ([3aae818](https://github.com/Artexis10/exomem/commit/3aae81858f8c1e58946cd67efa8b039a9969e92d))


### Bug Fixes

* **embeddings:** preload the model off the request path and stop revalidating cached weights ([#586](https://github.com/Artexis10/exomem/issues/586)) ([7bbceec](https://github.com/Artexis10/exomem/commit/7bbceec217a208914ebd57e38d3ae7ae3bd4ca0d))
* **graph:** converge a superseded publication instead of paying a doomed rebuild pass ([#577](https://github.com/Artexis10/exomem/issues/577)) ([4a0c790](https://github.com/Artexis10/exomem/commit/4a0c790b3fe8299e3ead674a6fdb33ed649f8699))
* **index:** index the vault when its root is reached through a symlink ([#556](https://github.com/Artexis10/exomem/issues/556)) ([929975e](https://github.com/Artexis10/exomem/commit/929975e7354b1dec29448ce663700a756aca85c6))
* **memory:** stop paying 26s for write suggestions the default reply discards ([#582](https://github.com/Artexis10/exomem/issues/582)) ([4f66c87](https://github.com/Artexis10/exomem/commit/4f66c87fede834ef5115f68e7fbcc6ae7b132e18))
* **ops:** fail the upgrade when the installed version does not change ([#587](https://github.com/Artexis10/exomem/issues/587)) ([1b33efe](https://github.com/Artexis10/exomem/commit/1b33efe6a2a239d6cbcaee02536f60cf6773f4ad))

## [0.52.3](https://github.com/Artexis10/exomem/compare/v0.52.2...v0.52.3) (2026-08-16)


### Bug Fixes

* **embeddings:** refuse catch-up unless the change log covers the whole delta ([#567](https://github.com/Artexis10/exomem/issues/567)) ([777eff1](https://github.com/Artexis10/exomem/commit/777eff14cd57bef724f4baa39251e73b11509959))
* **governance:** classify governed refusals in the mutation journal ([#564](https://github.com/Artexis10/exomem/issues/564)) ([65e529c](https://github.com/Artexis10/exomem/commit/65e529c467dba41a0c9a5c301e49414e857e7c10))
* **graph:** classify the Class B stabilization exhaustion so the publication-refusal memo arms ([#575](https://github.com/Artexis10/exomem/issues/575)) ([65ad65a](https://github.com/Artexis10/exomem/commit/65ad65a7b6f1bac8febc51ab6594dbd03343d29b))
* **lexstore:** reap abandoned lexical rebuild temporaries ([#563](https://github.com/Artexis10/exomem/issues/563)) ([efdd0e5](https://github.com/Artexis10/exomem/commit/efdd0e54e0fbe167bf123da20799a3d922eace20))
* **memory:** preserve the newline when splicing a block-valued frontmatter field ([#562](https://github.com/Artexis10/exomem/issues/562)) ([73c72cc](https://github.com/Artexis10/exomem/commit/73c72cc108c4a9673f3a10141ba8db16c463ec0f))
* **ops:** resolve the log directory outside the wheel venv ([#569](https://github.com/Artexis10/exomem/issues/569)) ([2f13afb](https://github.com/Artexis10/exomem/commit/2f13afb13fb76a0000997bcebe1c422fe14739b9))

## [0.52.2](https://github.com/Artexis10/exomem/compare/v0.52.1...v0.52.2) (2026-08-15)


### Bug Fixes

* **contract:** stop the identity census walking trash and failing closed on deleted pages ([#547](https://github.com/Artexis10/exomem/issues/547)) ([9b0f7ec](https://github.com/Artexis10/exomem/commit/9b0f7ec76b7cc37d625c01b0df5a836b21a808b3))

## [0.52.1](https://github.com/Artexis10/exomem/compare/v0.52.0...v0.52.1) (2026-08-15)


### Bug Fixes

* **benchmarks:** match update-probe markers inside rendered provider text ([#533](https://github.com/Artexis10/exomem/issues/533)) ([0bc46d6](https://github.com/Artexis10/exomem/commit/0bc46d6a8fe9b122732c12fabed4015b845304d9))
* **benchmarks:** read the pinned LongMemEval release as the data it actually is ([#532](https://github.com/Artexis10/exomem/issues/532)) ([423b091](https://github.com/Artexis10/exomem/commit/423b0911fbf9a29cc7e44b1773146f5bb3384125))

## [0.52.0](https://github.com/Artexis10/exomem/compare/v0.51.0...v0.52.0) (2026-08-15)


### Features

* **benchmarks:** add the Basic Memory controlled-direct row ([cf38bb5](https://github.com/Artexis10/exomem/commit/cf38bb55739eabc6b2fa272be16fe3c698db8680))
* **benchmarks:** give the export somewhere to put what the guest observed ([542d8a4](https://github.com/Artexis10/exomem/commit/542d8a4f413a4260889811a4ae40d8299252f7d6))
* **benchmarks:** record the founder acknowledgment of amendment sequence 1 ([#535](https://github.com/Artexis10/exomem/issues/535)) ([a98d4a6](https://github.com/Artexis10/exomem/commit/a98d4a6b356547a6660fde1a145288891e79a5d8))
* **benchmarks:** report per-op ingest latency in membench ([#520](https://github.com/Artexis10/exomem/issues/520)) ([a3c60d5](https://github.com/Artexis10/exomem/commit/a3c60d555778d66168614e2ac16339735cdd0026))
* **doctor:** add write-path observability checks ([#518](https://github.com/Artexis10/exomem/issues/518)) ([2f13a1f](https://github.com/Artexis10/exomem/commit/2f13a1ff021cf486e2ed32dbe6f311c23840cd69))
* **edit:** accept validate_only as a top-level edit_memory field ([#519](https://github.com/Artexis10/exomem/issues/519)) ([aec913f](https://github.com/Artexis10/exomem/commit/aec913f21e5a2825b5e3859db704b6019030e5be))
* **gate:** bound the read-after-write and cold-preflight cost in the write-latency gate ([#527](https://github.com/Artexis10/exomem/issues/527)) ([8a21078](https://github.com/Artexis10/exomem/commit/8a21078fd96de055fd9c22b47e5a573cf6fc2ed1))
* **memory:** add the epistemic loop primitives ([#530](https://github.com/Artexis10/exomem/issues/530)) ([74d7457](https://github.com/Artexis10/exomem/commit/74d74578af53b96a79c69fda40c0108e0307fc42))
* **memory:** advise when a page outgrows its own declared scope ([#538](https://github.com/Artexis10/exomem/issues/538)) ([483dc27](https://github.com/Artexis10/exomem/commit/483dc272cf1845ad28548906fc9e34a126f851f5))
* **memory:** audit derivation chains for double-counting and cycles ([#515](https://github.com/Artexis10/exomem/issues/515)) ([4c8ac71](https://github.com/Artexis10/exomem/commit/4c8ac71488a45aa16fbf9a55d6f4afac8aeadb26))
* **memory:** instrument the write path with per-phase timings and metrics ([#523](https://github.com/Artexis10/exomem/issues/523)) ([993001b](https://github.com/Artexis10/exomem/commit/993001b66789bcbfa0750312d78d6e98877abed7))
* **memory:** surface authored contradictions and a competing-alternatives stance ([#524](https://github.com/Artexis10/exomem/issues/524)) ([e4e57a9](https://github.com/Artexis10/exomem/commit/e4e57a978c682f9e5663f113599ff289869cfab2))
* **planning:** add read-only planned-vs-recorded review ([#525](https://github.com/Artexis10/exomem/issues/525)) ([14b524a](https://github.com/Artexis10/exomem/commit/14b524a5d16bd4ce790aaeaa43783145b39a4d33))
* **planning:** link plans to their motivating knowledge ([#513](https://github.com/Artexis10/exomem/issues/513)) ([8e077e4](https://github.com/Artexis10/exomem/commit/8e077e47a30dc579022ba763717077c00c771d79))
* **readiness:** report the mutation boundary honestly and attribute contention ([#522](https://github.com/Artexis10/exomem/issues/522)) ([5af122a](https://github.com/Artexis10/exomem/commit/5af122adcd9910013609e983f63bda891e909f4c))


### Bug Fixes

* **benchmarks:** derive the LME CLI provider choices from the registry ([5c14472](https://github.com/Artexis10/exomem/commit/5c14472db2c9283f2f670f2b9bcd4749ef6b848b))
* **embeddings:** route suppressed-path purges through the shared index and log strand probes ([#534](https://github.com/Artexis10/exomem/issues/534)) ([bc4b404](https://github.com/Artexis10/exomem/commit/bc4b4044012cbe47cc595e6b95a8051040664850))
* **graph:** publish without depending on the reader, and stop failures poisoning vault freshness ([#541](https://github.com/Artexis10/exomem/issues/541)) ([86f6e3b](https://github.com/Artexis10/exomem/commit/86f6e3b218ad53886a85c64559ee8aeea93b94b6))
* **memory:** close the confidence-exclusion write bypass ([#512](https://github.com/Artexis10/exomem/issues/512)) ([ed9c967](https://github.com/Artexis10/exomem/commit/ed9c967a51bfefc959779b7f41cf51d129b610d2))
* **memory:** corpus-cache lifecycle honesty — classified publish failures and populate-on-miss ([#540](https://github.com/Artexis10/exomem/issues/540)) ([3e0e7bd](https://github.com/Artexis10/exomem/commit/3e0e7bd065c424c020591dd08c0ac4e9c556ff32))
* **memory:** thread the validating census into the preflight validity token ([#537](https://github.com/Artexis10/exomem/issues/537)) ([e26e9e8](https://github.com/Artexis10/exomem/commit/e26e9e81342ac0b2eadcce59dd7365ef7baa5970))
* **mutation:** show the warnings behind warnings_count in compact responses ([#507](https://github.com/Artexis10/exomem/issues/507)) ([c708d66](https://github.com/Artexis10/exomem/commit/c708d66baad1f70f615f215623f7ffbe4d80783e))
* **write:** fail loud with a distinct code when a reviewed transition token has expired ([#536](https://github.com/Artexis10/exomem/issues/536)) ([cc9d2d9](https://github.com/Artexis10/exomem/commit/cc9d2d98ed7ece2553b55d8a732020d717bfed32))

## [0.51.0](https://github.com/Artexis10/exomem/compare/v0.50.0...v0.51.0) (2026-08-14)


### Features

* **hosted:** compose 0.50 deployment lock ([#475](https://github.com/Artexis10/exomem/issues/475)) ([cb9ccea](https://github.com/Artexis10/exomem/commit/cb9ccea6e7327078df01556f3917a181b991bdc7))
* **server:** allow a loopback-only HTTP server without GitHub OAuth ([#500](https://github.com/Artexis10/exomem/issues/500)) ([458cf05](https://github.com/Artexis10/exomem/commit/458cf05868f6eb0b4754259fad45ec05f06910e4))


### Bug Fixes

* **doctor:** prove the ONNX vector lane instead of reporting it absent ([#493](https://github.com/Artexis10/exomem/issues/493)) ([d79d4d7](https://github.com/Artexis10/exomem/commit/d79d4d7d779bf411406cee018a6da698722a923a))
* **doctor:** resolve Tesseract the way the runtime does ([#499](https://github.com/Artexis10/exomem/issues/499)) ([609e2da](https://github.com/Artexis10/exomem/commit/609e2da9e9f4c5c184b286915a29bd1a689e4bd3))
* **hooks:** stay silent until the client has loaded the MCP server ([#496](https://github.com/Artexis10/exomem/issues/496)) ([1cc824f](https://github.com/Artexis10/exomem/commit/1cc824f5bbe39a9e0dec673ae2926346932cfa27))
* **hosted:** compose destroy authority lock ([#492](https://github.com/Artexis10/exomem/issues/492)) ([19b918d](https://github.com/Artexis10/exomem/commit/19b918d796a6d23390ef41fb5460b6804bf86f19))
* **hosted:** compose maintenance lease provisioner lock ([#490](https://github.com/Artexis10/exomem/issues/490)) ([3ce6220](https://github.com/Artexis10/exomem/commit/3ce62203fb4e3c6bf85f780c71fa8179bda60a75))
* **hosted:** release maintenance leases with Kubernetes 35 ([#489](https://github.com/Artexis10/exomem/issues/489)) ([a7c35f4](https://github.com/Artexis10/exomem/commit/a7c35f49e98266c4bde608262c4630d4bab734d1))
* **hosted:** scope deletion authority to destructive actions ([#491](https://github.com/Artexis10/exomem/issues/491)) ([c5dc218](https://github.com/Artexis10/exomem/commit/c5dc218703f92fe268b5b3c99add18daf7d827ba))
* **init:** refresh the vault's shipped schema docs instead of freezing them ([#502](https://github.com/Artexis10/exomem/issues/502)) ([890e0fe](https://github.com/Artexis10/exomem/commit/890e0fe46b3a2bb7c07de29e6440f4e7fa7dbe48))
* **install:** add a CPU-only ONNX profile; document the uv pin workaround ([#495](https://github.com/Artexis10/exomem/issues/495)) ([3205aef](https://github.com/Artexis10/exomem/commit/3205aef460369a60c7129650dd457207c513284f))
* **memory:** stop re-reviewing a relation disposition that cannot have changed ([#497](https://github.com/Artexis10/exomem/issues/497)) ([885a753](https://github.com/Artexis10/exomem/commit/885a7532c8710a0ae2b6007d5922c5059e84799b))
* repair template write recovery ([#472](https://github.com/Artexis10/exomem/issues/472)) ([659e01f](https://github.com/Artexis10/exomem/commit/659e01f8fd11ba52d9616c6c990672b4cd983cd5))
* **setup:** name the failing ancestor and stop the hook step tracebacking ([#494](https://github.com/Artexis10/exomem/issues/494)) ([87de21c](https://github.com/Artexis10/exomem/commit/87de21c46055a8b8836c8ca00d9aa5b851ca7952))

## [0.50.0](https://github.com/Artexis10/exomem/compare/v0.49.0...v0.50.0) (2026-08-14)


### Features

* **benchmarks:** add competitive evaluation programme substrate ([#468](https://github.com/Artexis10/exomem/issues/468)) ([a9b0039](https://github.com/Artexis10/exomem/commit/a9b003945442f5232fef90097558d420c3ebd9cb))
* **hosted:** compose 0.49 deployment lock ([#465](https://github.com/Artexis10/exomem/issues/465)) ([304ee5d](https://github.com/Artexis10/exomem/commit/304ee5dc645d34bc024b2ae441519e9f09c9440b))


### Bug Fixes

* **benchmarks:** retire direct-provider lease state ([3684859](https://github.com/Artexis10/exomem/commit/36848591d337f3d894e9c368a1d5c3eca63b4e2a))
* **benchmarks:** secure direct lifecycle custody ([96ea961](https://github.com/Artexis10/exomem/commit/96ea9611e94a0b42d7dbe6c71188ce2fb07939bb))
* **ci:** enable benchmark sandbox execution ([8f9efd6](https://github.com/Artexis10/exomem/commit/8f9efd63eb1c112d469ed68b535bc80293d75dc8))
* **ci:** provision benchmark contract dependencies ([90e1c64](https://github.com/Artexis10/exomem/commit/90e1c646a951b4d4774e12c1a0fa19b70d2c57c7))
* **ci:** stabilize benchmark verification ([1e68d2b](https://github.com/Artexis10/exomem/commit/1e68d2b6c0d358cb76bceadcb2a33c4337753bae))
* **governance:** close disclosure crossover ([#464](https://github.com/Artexis10/exomem/issues/464)) ([1a02d95](https://github.com/Artexis10/exomem/commit/1a02d9594019669b075c3a02bbeaa61be1d8d0da))
* **governance:** fail closed on unresolved binary membership ([5165668](https://github.com/Artexis10/exomem/commit/5165668527349263417d10d0de5ed6418d4c0390))
* **governance:** lazy-load membership sidecars ([#470](https://github.com/Artexis10/exomem/issues/470)) ([28615f7](https://github.com/Artexis10/exomem/commit/28615f7f3f8113ef1c5e9b256f59c44b872423d5))
* **governance:** update archived spec test paths ([#461](https://github.com/Artexis10/exomem/issues/461)) ([fc5b698](https://github.com/Artexis10/exomem/commit/fc5b698c0a64015a31883494752043ca492fd57b))
* **hosted:** align provisioner namespace contract ([#474](https://github.com/Artexis10/exomem/issues/474)) ([7deb3dd](https://github.com/Artexis10/exomem/commit/7deb3dd379c56b3188e99095688c9a118d7c07b6))
* **hosted:** bound deletion dispatcher calls ([#469](https://github.com/Artexis10/exomem/issues/469)) ([716924a](https://github.com/Artexis10/exomem/commit/716924ac07c3a60e446c8cfa31e9a59db075822d))
* **hosted:** refresh v2 client artifacts ([#463](https://github.com/Artexis10/exomem/issues/463)) ([52454f0](https://github.com/Artexis10/exomem/commit/52454f05aef15c130815b7c2d1064f007d416877))
* make media graph completion durable ([#473](https://github.com/Artexis10/exomem/issues/473)) ([e5b13f0](https://github.com/Artexis10/exomem/commit/e5b13f0e8093bdd1bf43dd4c7512c98a43a8404a))
* restore Windows governance durability ([#471](https://github.com/Artexis10/exomem/issues/471)) ([3e0bac4](https://github.com/Artexis10/exomem/commit/3e0bac4c63b93c277c4b06abdfbb13d6b4efede7))

## [0.49.0](https://github.com/Artexis10/exomem/compare/v0.48.0...v0.49.0) (2026-08-13)


### Features

* **records:** add readable child presentations ([#457](https://github.com/Artexis10/exomem/issues/457)) ([4b405f5](https://github.com/Artexis10/exomem/commit/4b405f5c6832b4452adca419a13e238aad284385))


### Bug Fixes

* drain deferred work and surface runtime failures ([47f56c8](https://github.com/Artexis10/exomem/commit/47f56c8bc34ce0ee17cef5d6fcec42d793324823))
* **hosted:** release same-candidate discard capacity ([#458](https://github.com/Artexis10/exomem/issues/458)) ([02a1212](https://github.com/Artexis10/exomem/commit/02a121271f96644df0f60d770d97812058214e17))
* **hosted:** report published runtime schema digest ([#459](https://github.com/Artexis10/exomem/issues/459)) ([6d972fb](https://github.com/Artexis10/exomem/commit/6d972fb0a955464e5c85669443284210ab55870f))
* **planning:** stop ancestor traversal at roots ([#453](https://github.com/Artexis10/exomem/issues/453)) ([5c56ffd](https://github.com/Artexis10/exomem/commit/5c56ffd5412b228bb6c97055298e52f58aa62eab))

## [Unreleased]

### Bug Fixes

* drain semantic and full deferred-index work from bounded reconcile passes, including
  a non-zero quiet-mode throttle, and make deferred-work status and doctor reporting
  actionable
* make `exomem mode` clean up failed temporary writes and report machine-config
  permission failures without a traceback
* report pre-existing unsafe Windows idempotency DACLs with the exact path and explicit
  `icacls.exe` remediation, while retaining fail-closed principal-private state

## [0.48.0](https://github.com/Artexis10/exomem/compare/v0.47.0...v0.48.0) (2026-08-12)


### Features

* **hosted:** compose ready recovery deployment lock ([3dc2c54](https://github.com/Artexis10/exomem/commit/3dc2c549c410f4a798c48e2a58c6cedc47a42506))
* **records:** add first-class lifecycle and hosted release ([#452](https://github.com/Artexis10/exomem/issues/452)) ([b49ad33](https://github.com/Artexis10/exomem/commit/b49ad338dc3bbff213af5c3f81fd1ba8e3a0fd6a))


### Bug Fixes

* **hosted:** disable recovery pod service links ([#451](https://github.com/Artexis10/exomem/issues/451)) ([d5c128a](https://github.com/Artexis10/exomem/commit/d5c128a3000ff3071596784ffb23869e221538e5))

## [0.47.0](https://github.com/Artexis10/exomem/compare/v0.46.0...v0.47.0) (2026-08-12)


### Features

* **graph:** rebuild outside the mutation boundary ([2e6cfbc](https://github.com/Artexis10/exomem/commit/2e6cfbceed5adf804bc1f658760fa374a0e30092))


### Bug Fixes

* **hosted:** recover successful init retry at revision 0006 ([#448](https://github.com/Artexis10/exomem/issues/448)) ([17ba4d3](https://github.com/Artexis10/exomem/commit/17ba4d39f5d56177c4242ef4ece03b53c60b5649))

## [0.46.0](https://github.com/Artexis10/exomem/compare/v0.45.0...v0.46.0) (2026-08-11)


### Features

* **hosted:** compose v0.45 deployment lock ([#439](https://github.com/Artexis10/exomem/issues/439)) ([7fd0e88](https://github.com/Artexis10/exomem/commit/7fd0e885c0baf26151557724af31574d942c7cfd))
* **hosted:** select provisioner cell ingress fix ([#441](https://github.com/Artexis10/exomem/issues/441)) ([e0b4525](https://github.com/Artexis10/exomem/commit/e0b45253f6bad329de6bb3cfd317ec21df195e00))
* **planning:** add multi-horizon planning ([8f2b21b](https://github.com/Artexis10/exomem/commit/8f2b21bff112383d50f16d311d57151a4ac5309b))


### Bug Fixes

* **hosted:** accept successful init job retries ([#443](https://github.com/Artexis10/exomem/issues/443)) ([568c82c](https://github.com/Artexis10/exomem/commit/568c82c9912ade1584afac447b188ad72c1f7747))
* **hosted:** allow provisioner cell health ingress ([#440](https://github.com/Artexis10/exomem/issues/440)) ([e347779](https://github.com/Artexis10/exomem/commit/e347779959cb8a8b49e7d62851aa11bb3cd769a6))
* **hosted:** correct retained private contract evidence ([#442](https://github.com/Artexis10/exomem/issues/442)) ([d2471d1](https://github.com/Artexis10/exomem/commit/d2471d100f8e035bac7a4ba51b40e4a7317e0450))
* **hosted:** recover deleted init jobs ([979ad25](https://github.com/Artexis10/exomem/commit/979ad2586382e2129361ec1533e602a5f1eb62ed))
* **hosted:** recover init retry operation ([#445](https://github.com/Artexis10/exomem/issues/445)) ([ec817c5](https://github.com/Artexis10/exomem/commit/ec817c598b22c03b2fdd0c0568aceaabed1c99d9))

## [0.45.0](https://github.com/Artexis10/exomem/compare/v0.44.0...v0.45.0) (2026-08-11)


### Features

* **hosted:** compose v0.44 deployment lock ([ee5cb9e](https://github.com/Artexis10/exomem/commit/ee5cb9e755b85dab8ca04b0685123bcb16ac498d))
* **hosted:** select atomic PV label provisioner ([d014d0b](https://github.com/Artexis10/exomem/commit/d014d0b496e757634361c09db9cafa780d7e3e33))
* **records:** expose collection authoring contract ([#435](https://github.com/Artexis10/exomem/issues/435)) ([159d62a](https://github.com/Artexis10/exomem/commit/159d62a6069bfcf646ec69a9e2e4374af263fb91))


### Bug Fixes

* **hosted:** install release proof dependencies ([#432](https://github.com/Artexis10/exomem/issues/432)) ([5895ac9](https://github.com/Artexis10/exomem/commit/5895ac98330bb63651a2083ae9fe86c43287fa35))
* **hosted:** label recovered PV atomically ([#433](https://github.com/Artexis10/exomem/issues/433)) ([682489a](https://github.com/Artexis10/exomem/commit/682489a87f958e95052549c35b9ba780145a575a))

## [0.44.0](https://github.com/Artexis10/exomem/compare/v0.43.0...v0.44.0) (2026-08-11)


### Features

* **memory:** complete note-connectivity follow-ups ([7d47065](https://github.com/Artexis10/exomem/commit/7d470659eabd01529ebbf28117d7eb3ce1e4232e))


### Bug Fixes

* **hosted:** atomically label bound volumes ([a35b4db](https://github.com/Artexis10/exomem/commit/a35b4dbc054775b0acfa5b091483cf395f58af11))


### Performance

* **ci:** cache hosted validator bundle ([#426](https://github.com/Artexis10/exomem/issues/426)) ([608116e](https://github.com/Artexis10/exomem/commit/608116ee4dbe645354d5f6ae0098db85cd326eea))

## [0.43.0](https://github.com/Artexis10/exomem/compare/v0.42.0...v0.43.0) (2026-08-11)


### Features

* **hosted:** add governed database credential rotation ([#423](https://github.com/Artexis10/exomem/issues/423)) ([ca76488](https://github.com/Artexis10/exomem/commit/ca76488e9aed3ec15178de387b0a69219816a4e8))
* **hosted:** compose v0.42 deployment lock ([#421](https://github.com/Artexis10/exomem/issues/421)) ([725e5c9](https://github.com/Artexis10/exomem/commit/725e5c9432ed2d49ed678058c26f7a8c9491fc42))


### Performance

* **ci:** shard the full test matrix ([#425](https://github.com/Artexis10/exomem/issues/425)) ([042d233](https://github.com/Artexis10/exomem/commit/042d2330e51a62d4629c78414a8f0a80af0fb73d))

## [0.42.0](https://github.com/Artexis10/exomem/compare/v0.41.0...v0.42.0) (2026-08-10)


### Features

* **memory:** preserve client artifacts ([#415](https://github.com/Artexis10/exomem/issues/415)) ([229df96](https://github.com/Artexis10/exomem/commit/229df9678e3e23d054bf82fe09e6ac6a0e4a04c7))


### Bug Fixes

* **memory:** repair existing edit review handshake ([#411](https://github.com/Artexis10/exomem/issues/411)) ([665d2f4](https://github.com/Artexis10/exomem/commit/665d2f4fd75ceca4b978017621fa248575238a67))
* **release:** publish from the created tag ([#419](https://github.com/Artexis10/exomem/issues/419)) ([0a7e78e](https://github.com/Artexis10/exomem/commit/0a7e78e7d9d53619c74df0dd78e8754d4ebdde6d))

## [0.41.0](https://github.com/Artexis10/exomem/compare/v0.40.0...v0.41.0) (2026-08-10)


### Features

* **hosted:** recompose deployment lock for 0.40.0 ([#408](https://github.com/Artexis10/exomem/issues/408)) ([89b73a7](https://github.com/Artexis10/exomem/commit/89b73a7a460672916a09c0bd4a6454805fa22b3a))


### Bug Fixes

* **hosted:** admit exact tenant PVC quantities ([8a2d4dd](https://github.com/Artexis10/exomem/commit/8a2d4dd0a2559830d2c14f733c908b2de15f4871))
* **hosted:** admit legacy runtime images ([2d9f798](https://github.com/Artexis10/exomem/commit/2d9f798b44eda905458d15ea22d6e3c1367cee1c))
* **hosted:** deploy credential Secret admission fix ([b391fea](https://github.com/Artexis10/exomem/commit/b391fea82fb2d999e0b0c5a0329dc6b27aa6b9c6))
* **hosted:** keep operator logging off read-only roots ([#417](https://github.com/Artexis10/exomem/issues/417)) ([64eb719](https://github.com/Artexis10/exomem/commit/64eb7191c350eb56bc20d957ac6e5f0f401ff129))
* **hosted:** label credential Secret for admission ([#410](https://github.com/Artexis10/exomem/issues/410)) ([55def93](https://github.com/Artexis10/exomem/commit/55def931966bfe9985bc449334971f3ac8245a10))
* **records:** harden installed E2E and CI diagnostics ([916d5f1](https://github.com/Artexis10/exomem/commit/916d5f1b9cde23778669264c78aaf1dd2274b86b))

## [0.40.0](https://github.com/Artexis10/exomem/compare/v0.39.2...v0.40.0) (2026-08-10)


### Features

* **benchmarks:** memory-proof benchmark with compiled ingestion altitude ([#390](https://github.com/Artexis10/exomem/issues/390)) ([7a140a2](https://github.com/Artexis10/exomem/commit/7a140a23f5884d4ccd6a5c3ffb56d65ac8105a17))
* **hosted:** admit 0.39.2 over the v1 provisioner protocol ([#401](https://github.com/Artexis10/exomem/issues/401)) ([68a2e62](https://github.com/Artexis10/exomem/commit/68a2e62332f485c91f015cd342aa9633967b9a22))
* **hosted:** complete the active K3s ciphertext set for the platform install ([#391](https://github.com/Artexis10/exomem/issues/391)) ([b4f8868](https://github.com/Artexis10/exomem/commit/b4f88685213dce3af84e7eb147a77f9ac6116aaf))
* **hosted:** recompose the deployment lock on 0.39.1 ([#383](https://github.com/Artexis10/exomem/issues/383)) ([157ec8b](https://github.com/Artexis10/exomem/commit/157ec8b92d6b6c132bbb0fd451a208705f9da0b0))
* **hosted:** recompose the deployment lock on 0.39.2 ([#388](https://github.com/Artexis10/exomem/issues/388)) ([3222b4a](https://github.com/Artexis10/exomem/commit/3222b4a61aba8cd4e86b65a6018b10ef6ae33cea))
* **marketplace:** add the missing directory evidence signer ([#399](https://github.com/Artexis10/exomem/issues/399)) ([77e3cb9](https://github.com/Artexis10/exomem/commit/77e3cb9f6811e27c471d84d2a08f83cfbd4cadae))
* **marketplace:** carry listing identity and advertise public admission ([#398](https://github.com/Artexis10/exomem/issues/398)) ([abc9193](https://github.com/Artexis10/exomem/commit/abc919376e0fd818c9e23529d1faec711dff037b))
* **memory:** add prominence levels for how much Exomem speaks up ([#389](https://github.com/Artexis10/exomem/issues/389)) ([d5204a8](https://github.com/Artexis10/exomem/commit/d5204a841b721a134c90e508cb0e79d05cdbebab))
* **records:** add first-class mutable records ([#405](https://github.com/Artexis10/exomem/issues/405)) ([167b164](https://github.com/Artexis10/exomem/commit/167b164d37e181c98cdeda044ed0e9e5731f12f2))


### Bug Fixes

* **hosted:** let the provisioner API and the capacity workers actually start ([#394](https://github.com/Artexis10/exomem/issues/394)) ([ac7b2bb](https://github.com/Artexis10/exomem/commit/ac7b2bbb10e94d4c4037a2f9d5063e18e8117018))
* **hosted:** let traefik carry the tunnel's forwarded scheme ([#400](https://github.com/Artexis10/exomem/issues/400)) ([2b3566a](https://github.com/Artexis10/exomem/commit/2b3566a9fe982560f1e3c5dc7aa21a412112d500))
* **hosted:** mount the capacity contract as a regular file, not a symlink ([#395](https://github.com/Artexis10/exomem/issues/395)) ([55da085](https://github.com/Artexis10/exomem/commit/55da08592507929fff5576d0626d33823b96c611))
* **hosted:** read the server location HCloud actually returns ([#404](https://github.com/Artexis10/exomem/issues/404)) ([75683ec](https://github.com/Artexis10/exomem/commit/75683ec3a8b00d8d8ea70611287092995ed06e93))
* **hosted:** satisfy tenant namespace admission contract ([#407](https://github.com/Artexis10/exomem/issues/407)) ([08214f9](https://github.com/Artexis10/exomem/commit/08214f94a985dd56ad44ef38def10486117f6748))
* **hosted:** stop the scheduler CronJob colliding with the durability one ([#393](https://github.com/Artexis10/exomem/issues/393)) ([fcb24a6](https://github.com/Artexis10/exomem/commit/fcb24a6945262a041bddd9d1ca08db27a9855c5f))
* **hosted:** stop traefik asking for a load balancer the cluster cannot provide ([#396](https://github.com/Artexis10/exomem/issues/396)) ([6b3b5d1](https://github.com/Artexis10/exomem/commit/6b3b5d10fcb43df3c151eac5e5942f938067d470))
* **memory:** make guarded writes and the compact bootstrap readable to clients ([#392](https://github.com/Artexis10/exomem/issues/392)) ([65758a2](https://github.com/Artexis10/exomem/commit/65758a224766dda1383f701901343c28945b0196))
* **memory:** pin the reviewed instant so a validated edit survives a clock tick ([#402](https://github.com/Artexis10/exomem/issues/402)) ([9665d31](https://github.com/Artexis10/exomem/commit/9665d314af02756111e3803fe842cdf57bb06614))

## [0.39.2](https://github.com/Artexis10/exomem/compare/v0.39.1...v0.39.2) (2026-08-07)


### Bug Fixes

* **memory:** accept draft tokens minted across the UTC day boundary ([#384](https://github.com/Artexis10/exomem/issues/384)) ([39655ba](https://github.com/Artexis10/exomem/commit/39655ba8f0b0025d17b9c57cc9dc0c95807fac02))

## [0.39.1](https://github.com/Artexis10/exomem/compare/v0.39.0...v0.39.1) (2026-08-07)


### Bug Fixes

* **auth:** accept private_key_jwt client assertions at a domain root ([#380](https://github.com/Artexis10/exomem/issues/380)) ([91c13a1](https://github.com/Artexis10/exomem/commit/91c13a12a8d81bae41c34c8a8872bf430e54bc84))

## [0.39.0](https://github.com/Artexis10/exomem/compare/v0.38.0...v0.39.0) (2026-08-05)


### Features

* **hosted:** compose the deployment lock pair and open the install gate ([#376](https://github.com/Artexis10/exomem/issues/376)) ([78e09b7](https://github.com/Artexis10/exomem/commit/78e09b76fe0c577c5d75c407778d3dcb3403853b))
* **memory:** record note knowledge time to the second ([#375](https://github.com/Artexis10/exomem/issues/375)) ([77ebc01](https://github.com/Artexis10/exomem/commit/77ebc01eb9989c1e1c2a451fc8a69897a0c13504))


### Bug Fixes

* **find:** recover degraded-profile retrieval with content-anchored majority-coverage retention ([#378](https://github.com/Artexis10/exomem/issues/378)) ([888eaab](https://github.com/Artexis10/exomem/commit/888eaab1244cfd432050a7e67dc33cc08ae15fd1))
* **provisioner:** accept a managed-provider runtime identity on Neon ([#379](https://github.com/Artexis10/exomem/issues/379)) ([35f2856](https://github.com/Artexis10/exomem/commit/35f28563bd623c5fa222172d5cd663452073583f))

## [0.38.0](https://github.com/Artexis10/exomem/compare/v0.37.0...v0.38.0) (2026-08-05)


### Features

* **embeddings:** serve the hosted bi-encoder on ONNX Runtime ([#373](https://github.com/Artexis10/exomem/issues/373)) ([612e6f4](https://github.com/Artexis10/exomem/commit/612e6f48222e47a99ff031b1f6b370b03d9adf67))

## [0.37.0](https://github.com/Artexis10/exomem/compare/v0.36.0...v0.37.0) (2026-08-04)


### Features

* **governance:** let a scope deny audiences it does not name ([#370](https://github.com/Artexis10/exomem/issues/370)) ([c66cf04](https://github.com/Artexis10/exomem/commit/c66cf0420a2e88f8628f8e7fb4ed203d512f1d7a))
* **memory:** measure real note connectivity and grow the relation vocabulary ([#369](https://github.com/Artexis10/exomem/issues/369)) ([6107d7b](https://github.com/Artexis10/exomem/commit/6107d7bb9c74aeeb6c9b8d1f336c91f3d815a6bf))
* **tui:** add exomem tui terminal interface ([#365](https://github.com/Artexis10/exomem/issues/365)) ([1151bfc](https://github.com/Artexis10/exomem/commit/1151bfc656d0ae2e072a2babadb639fb628cd9ab))


### Bug Fixes

* **governance:** close five fail-open and disclosure defects in the release plane ([#367](https://github.com/Artexis10/exomem/issues/367)) ([14ba1cc](https://github.com/Artexis10/exomem/commit/14ba1ccf418ebcf52224d7f70c4c6845fa3ff3b5))
* **hosted:** restore semantic recall in cells and move durability to daily ([#372](https://github.com/Artexis10/exomem/issues/372)) ([8e384f8](https://github.com/Artexis10/exomem/commit/8e384f8a5410d4382b4ecf816a979db419f2a63c))

## [0.36.0](https://github.com/Artexis10/exomem/compare/v0.35.1...v0.36.0) (2026-07-31)


### Features

* **hosted:** bind runtime deployment identity ([#361](https://github.com/Artexis10/exomem/issues/361)) ([5dbc34c](https://github.com/Artexis10/exomem/commit/5dbc34cb854e3240d92a6ace3f67c717b6681889))


### Bug Fixes

* **media:** stop sidecars nesting copies of themselves ([#363](https://github.com/Artexis10/exomem/issues/363)) ([defd69d](https://github.com/Artexis10/exomem/commit/defd69dc1ce8892168d4940b830d253fa07fabcb))

## [0.35.1](https://github.com/Artexis10/exomem/compare/v0.35.0...v0.35.1) (2026-07-30)


### Bug Fixes

* **ci:** authenticate hosted candidate verification ([#358](https://github.com/Artexis10/exomem/issues/358)) ([6cc0718](https://github.com/Artexis10/exomem/commit/6cc0718fc6baf294ed313662a889462aad56f164))
* **hosted:** harden marketplace contract and admission ([07bdc1c](https://github.com/Artexis10/exomem/commit/07bdc1c622fed752e44091b2015bc8c07ea7cb79))

## [0.35.0](https://github.com/Artexis10/exomem/compare/v0.34.0...v0.35.0) (2026-07-29)


### Features

* **governance:** add governed egress and cross-domain bridges ([#349](https://github.com/Artexis10/exomem/issues/349)) ([5bd533a](https://github.com/Artexis10/exomem/commit/5bd533aaeba1204ee2c8aa8e27624b309505588d))
* **hosted:** prepare marketplace distribution ([#348](https://github.com/Artexis10/exomem/issues/348)) ([253c9aa](https://github.com/Artexis10/exomem/commit/253c9aa365d7afd8829dc7843f1cac53353ac825))


### Bug Fixes

* **diagnostics:** confirm latency-gate failures and attribute graph holds ([#344](https://github.com/Artexis10/exomem/issues/344)) ([a9b4bf0](https://github.com/Artexis10/exomem/commit/a9b4bf0b6e65bc493e1d4b37f9e7f9357900d0ca))
* **governance:** block resolved policy-tree read aliases ([#338](https://github.com/Artexis10/exomem/issues/338)) ([6977e3a](https://github.com/Artexis10/exomem/commit/6977e3add5df585c02af17f7f59b8d1a3797bed9))
* **hosted:** identify the plugin descriptor by contract, not release ([#345](https://github.com/Artexis10/exomem/issues/345)) ([430d1f5](https://github.com/Artexis10/exomem/commit/430d1f5c8ac37797d2941373f3f3b5d23a565d59))
* **hosted:** prepare OpenAI marketplace submission ([#350](https://github.com/Artexis10/exomem/issues/350)) ([d103f31](https://github.com/Artexis10/exomem/commit/d103f31ef5443468874fdf2a7d98a5140836cc30))
* **release:** regenerate hosted plugin artifacts on the release branch ([#342](https://github.com/Artexis10/exomem/issues/342)) ([8b2769b](https://github.com/Artexis10/exomem/commit/8b2769ba35987dcc0d9ed5dd8d1d264852d2c61b))
* stop media-reconcile log flood from read-only-replica lease refusals ([#317](https://github.com/Artexis10/exomem/issues/317)) ([a4483e9](https://github.com/Artexis10/exomem/commit/a4483e9b95adf9514cd30b5f95ce705250a5e992))

## [0.34.0](https://github.com/Artexis10/exomem/compare/v0.33.0...v0.34.0) (2026-07-27)


### Features

* add manual cold standby operations ([#336](https://github.com/Artexis10/exomem/issues/336)) ([c972ef6](https://github.com/Artexis10/exomem/commit/c972ef6cf014de9e2e5a80acd64dd76e4df0a63d))
* **plugins:** add native hosted client packages ([#337](https://github.com/Artexis10/exomem/issues/337)) ([b171597](https://github.com/Artexis10/exomem/commit/b171597b36d0bfd5e6703bb20145778867806bad))


### Bug Fixes

* diagnose service label mismatches and clarify disposition wording ([#341](https://github.com/Artexis10/exomem/issues/341)) ([a820539](https://github.com/Artexis10/exomem/commit/a820539e70f87c5dbba6eee5613ef6ad9f4c6e7e))

## [0.33.0](https://github.com/Artexis10/exomem/compare/v0.32.0...v0.33.0) (2026-07-26)


### Features

* **governance:** add the governance kernel — policy, compiler, membership, pure evaluator ([#326](https://github.com/Artexis10/exomem/issues/326)) ([db1bb6e](https://github.com/Artexis10/exomem/commit/db1bb6ee19bf927b2c6bb08a04685169f998f636))
* **governance:** add the release gate — ladder, projector, principal, tokens, scrubber ([#329](https://github.com/Artexis10/exomem/issues/329)) ([7cebfe0](https://github.com/Artexis10/exomem/commit/7cebfe032d8eeb9240b173bad96b48af87bdf259))


### Bug Fixes

* **access:** enforce excluded tier on all direct-read surfaces ([#321](https://github.com/Artexis10/exomem/issues/321)) ([a23c306](https://github.com/Artexis10/exomem/commit/a23c3068eb31ee29c0870e74f2fa6dac15726a21))
* **ci:** skip generated Python bytecode in secret scan ([#334](https://github.com/Artexis10/exomem/issues/334)) ([93c13e6](https://github.com/Artexis10/exomem/commit/93c13e6811795304bb2d973c782312f78ffab7e2))
* **hosted:** preserve HCP backend proof HCL quoting ([#332](https://github.com/Artexis10/exomem/issues/332)) ([d83bcc2](https://github.com/Artexis10/exomem/commit/d83bcc2c37fadd1f917e5333ae61d382700db6fb))
* **media:** propagate deletion to CLIP rows and scene-frame derivatives ([#325](https://github.com/Artexis10/exomem/issues/325)) ([47b4a20](https://github.com/Artexis10/exomem/commit/47b4a20007fe91d43bcff79632142cd99e3cd906))
* share local clients and repair diagnostics ([#335](https://github.com/Artexis10/exomem/issues/335)) ([0476418](https://github.com/Artexis10/exomem/commit/0476418bd717bb05a6e293046fe2e0281a207736))
* **tests:** mint hosted transfer grants at call time, not at import ([#328](https://github.com/Artexis10/exomem/issues/328)) ([5c76ede](https://github.com/Artexis10/exomem/commit/5c76edeba3d24559343f60e72fd799b760a71db0))


### Performance

* bound broad category recall ([#331](https://github.com/Artexis10/exomem/issues/331)) ([78df4c4](https://github.com/Artexis10/exomem/commit/78df4c4d9f2d078aefb85c898fd9550ba289ca8a))

## [0.32.0](https://github.com/Artexis10/exomem/compare/v0.31.0...v0.32.0) (2026-07-25)


### Features

* move semantic validation and model loading outside the mutation boundary ([#327](https://github.com/Artexis10/exomem/issues/327)) ([4246bd8](https://github.com/Artexis10/exomem/commit/4246bd8a382a75127e9272b128847bda1cf23cc3))
* **registry:** publish exomem to the official MCP Registry ([#323](https://github.com/Artexis10/exomem/issues/323)) ([4fae99a](https://github.com/Artexis10/exomem/commit/4fae99a2207b181f4b5de2175e85c4c476e7cd7f))

## [0.31.0](https://github.com/Artexis10/exomem/compare/v0.30.1...v0.31.0) (2026-07-25)


### Features

* full observability and write-path reliability ([#320](https://github.com/Artexis10/exomem/issues/320)) ([da10c8b](https://github.com/Artexis10/exomem/commit/da10c8bc97dd91ef5ce83932f230f589d6f3e3c2))


### Bug Fixes

* **packaging:** add project URLs so PyPI links to the docs, source and site ([#319](https://github.com/Artexis10/exomem/issues/319)) ([58e181f](https://github.com/Artexis10/exomem/commit/58e181f706a1c6f423e915626a741b4476aa2ca7))

## [0.30.1](https://github.com/Artexis10/exomem/compare/v0.30.0...v0.30.1) (2026-07-24)


### Bug Fixes

* canonicalize path casing before stable-identity comparison ([#314](https://github.com/Artexis10/exomem/issues/314)) ([481278a](https://github.com/Artexis10/exomem/commit/481278ace902e9c43cfcf56c79dd016540c3676f))

## [0.30.0](https://github.com/Artexis10/exomem/compare/v0.29.3...v0.30.0) (2026-07-24)


### Features

* allow promoting a Source into Evidence ([#288](https://github.com/Artexis10/exomem/issues/288)) ([f50da6d](https://github.com/Artexis10/exomem/commit/f50da6dd16904828288db0963fe7eec0595659b2))
* **memory:** relation-filtered recall on find and ask_memory ([#313](https://github.com/Artexis10/exomem/issues/313)) ([79010a1](https://github.com/Artexis10/exomem/commit/79010a11f57ed2303d19006a64bbfa9d18546226))
* **memory:** ship portable indexed categories ([#308](https://github.com/Artexis10/exomem/issues/308)) ([56aa1d0](https://github.com/Artexis10/exomem/commit/56aa1d0a5fec93ead77d885d6f308b91113001e5))
* **memory:** teach cross-domain category examples ([#312](https://github.com/Artexis10/exomem/issues/312)) ([342f582](https://github.com/Artexis10/exomem/commit/342f582f849f6a6c44e6bd0ebb3d064d2cc29c7f))


### Bug Fixes

* close two write/read contract divergences and unbreak the checkpoint suite on Windows ([#289](https://github.com/Artexis10/exomem/issues/289)) ([e22788c](https://github.com/Artexis10/exomem/commit/e22788c3aa2fba45cf8fefb374e9a2bb97072be4))

## [0.29.3](https://github.com/Artexis10/exomem/compare/v0.29.2...v0.29.3) (2026-07-22)


### Bug Fixes

* **hooks:** parse Codex stop events ([#305](https://github.com/Artexis10/exomem/issues/305)) ([b3849b6](https://github.com/Artexis10/exomem/commit/b3849b694035065463b4c37ce827301239796f25))
* **plugin:** sync Codex capture hook ([#307](https://github.com/Artexis10/exomem/issues/307)) ([24fecae](https://github.com/Artexis10/exomem/commit/24fecae9d3d012f3829d7c30f20cde97b2793121))

## [0.29.2](https://github.com/Artexis10/exomem/compare/v0.29.1...v0.29.2) (2026-07-22)


### Bug Fixes

* restore fast reliable recall and writes ([#303](https://github.com/Artexis10/exomem/issues/303)) ([9e3b477](https://github.com/Artexis10/exomem/commit/9e3b477b1798a12c8a595791c8973563b7ca41ce))

## [0.29.1](https://github.com/Artexis10/exomem/compare/v0.29.0...v0.29.1) (2026-07-22)


### Bug Fixes

* **release:** enforce parseable squash titles ([#300](https://github.com/Artexis10/exomem/issues/300)) ([3e18da3](https://github.com/Artexis10/exomem/commit/3e18da378420f5599c47976dad40eaeb3f707454))

## [0.29.0](https://github.com/Artexis10/exomem/compare/v0.28.0...v0.29.0) (2026-07-21)


### Features

* survive session-store outages with stale-while-revalidate validation ([#292](https://github.com/Artexis10/exomem/issues/292)) ([a2dc541](https://github.com/Artexis10/exomem/commit/a2dc5414bc11366063c376acac7fa8458db20a34))

## [0.28.0](https://github.com/Artexis10/exomem/compare/v0.27.1...v0.28.0) (2026-07-21)


### Features

* make edge ingress deterministic and self-verifying ([#290](https://github.com/Artexis10/exomem/issues/290)) ([d5736af](https://github.com/Artexis10/exomem/commit/d5736afaa2c608b8f074e718a06b4d6783bdc2f6))

## [0.27.1](https://github.com/Artexis10/exomem/compare/v0.27.0...v0.27.1) (2026-07-21)


### Bug Fixes

* skip readonly subtrees in audit_fix instead of aborting the pass ([#286](https://github.com/Artexis10/exomem/issues/286)) ([90075de](https://github.com/Artexis10/exomem/commit/90075defd4690058d05b6230bbe7dd02422bef18))

## [0.27.0](https://github.com/Artexis10/exomem/compare/v0.26.0...v0.27.0) (2026-07-21)


### Features

* close Exomem write-path and agent friction ([#285](https://github.com/Artexis10/exomem/issues/285)) ([8fb365b](https://github.com/Artexis10/exomem/commit/8fb365b2e76ce5ca201072971e91e814f909cbe7))
* **deploy:** report install provenance and gate version deploys ([#279](https://github.com/Artexis10/exomem/issues/279)) ([ebf78d0](https://github.com/Artexis10/exomem/commit/ebf78d07bb5402e7e59eb6806276bd5b162f9331))
* integrate Adoption Studio with semantic units (packs, propose-time contract findings, Studio surface) ([#280](https://github.com/Artexis10/exomem/issues/280)) ([27d7530](https://github.com/Artexis10/exomem/commit/27d753076dcf81159c3f4b56f85a10556f385efe))

## [0.26.0](https://github.com/Artexis10/exomem/compare/v0.25.5...v0.26.0) (2026-07-20)


### Features

* deploy in one command and make skills first-class in every client ([#272](https://github.com/Artexis10/exomem/issues/272)) ([3761ef8](https://github.com/Artexis10/exomem/commit/3761ef8a7d2e31a5783eca8cbc592c047f4b3b7e))


### Bug Fixes

* name the blocking findings in SEMANTIC_CONTRACT_BLOCKED ([#277](https://github.com/Artexis10/exomem/issues/277)) ([a74b8af](https://github.com/Artexis10/exomem/commit/a74b8af236e4a4da03a5150e5f2358d27395d006))
* **plugin:** drop the manifest hooks key and state the vault prerequisite ([#276](https://github.com/Artexis10/exomem/issues/276)) ([2e965cc](https://github.com/Artexis10/exomem/commit/2e965cc156c1c8450936384977d3430e62896e8e))
* **plugin:** nest hook events under the top-level hooks key ([#274](https://github.com/Artexis10/exomem/issues/274)) ([e3ca96f](https://github.com/Artexis10/exomem/commit/e3ca96f5e4af13f680703bba889d83d8001acb6f))

## [0.25.5](https://github.com/Artexis10/exomem/compare/v0.25.4...v0.25.5) (2026-07-20)


### Bug Fixes

* keep a preferred replica reclaiming writer authority ([#271](https://github.com/Artexis10/exomem/issues/271)) ([eb07529](https://github.com/Artexis10/exomem/commit/eb075294220ff065b7055472b23ebc3d5808bc09))
* return the written slug and widen the mutation boundary timeout ([#269](https://github.com/Artexis10/exomem/issues/269)) ([1059305](https://github.com/Artexis10/exomem/commit/1059305f92cf90ba797a3d41d2feac13c95ef7d3))

## [0.25.4](https://github.com/Artexis10/exomem/compare/v0.25.3...v0.25.4) (2026-07-19)


### Bug Fixes

* **ci:** disable unconfigured hosted black-box schedule ([6b49b9d](https://github.com/Artexis10/exomem/commit/6b49b9d07a3d6b8089191e1939144cca679ea733))

## [0.25.3](https://github.com/Artexis10/exomem/compare/v0.25.2...v0.25.3) (2026-07-19)


### Bug Fixes

* harden Windows media, edits, and concurrent retrieval ([9911e13](https://github.com/Artexis10/exomem/commit/9911e13525a4faf08b1baf06671114e436b09413))

## [0.25.2](https://github.com/Artexis10/exomem/compare/v0.25.1...v0.25.2) (2026-07-19)


### Bug Fixes

* accept CRLF frontmatter field edits ([#263](https://github.com/Artexis10/exomem/issues/263)) ([24df7f5](https://github.com/Artexis10/exomem/commit/24df7f561f542e8aa7368e2e277f52695bbaeb6f))
* defer media work on follower replicas ([#261](https://github.com/Artexis10/exomem/issues/261)) ([25317cb](https://github.com/Artexis10/exomem/commit/25317cb0be7d13dda104624bf751fcb098c9c075))

## [0.25.1](https://github.com/Artexis10/exomem/compare/v0.25.0...v0.25.1) (2026-07-19)


### Bug Fixes

* repair Windows hook atomic replacement ([#260](https://github.com/Artexis10/exomem/issues/260)) ([5960e6f](https://github.com/Artexis10/exomem/commit/5960e6f590be1e65330f19f1b7fcd5b7b001defa))

## [0.25.0](https://github.com/Artexis10/exomem/compare/v0.24.2...v0.25.0) (2026-07-19)


### Features

* harden writes and proactive entity capture ([#258](https://github.com/Artexis10/exomem/issues/258)) ([9ef69ef](https://github.com/Artexis10/exomem/commit/9ef69ef0b5d2b7b2c6609b291cd03003a12d0850))

## [0.24.2](https://github.com/Artexis10/exomem/compare/v0.24.1...v0.24.2) (2026-07-18)


### Features

* add durable OAuth refresh tokens ([#255](https://github.com/Artexis10/exomem/issues/255)) ([4298567](https://github.com/Artexis10/exomem/commit/4298567fceee1dc10d235cce487b2c8b97d6b953))

## [0.24.1](https://github.com/Artexis10/exomem/compare/v0.24.0...v0.24.1) (2026-07-18)


### Bug Fixes

* prevent stale connector rollouts ([#253](https://github.com/Artexis10/exomem/issues/253)) ([87953b0](https://github.com/Artexis10/exomem/commit/87953b056713e9cbf840aefda2843b486a815c19))

## [0.24.0](https://github.com/Artexis10/exomem/compare/v0.23.0...v0.24.0) (2026-07-16)


### Features

* Adoption Studio v1 — governed adoption runs, agent proposals, Studio UI, hosted staging ([#234](https://github.com/Artexis10/exomem/issues/234)) ([74341fa](https://github.com/Artexis10/exomem/commit/74341fa4bc7f1dfe203ebc2c597846032b8d759e))
* complete the semantic language product contract ([#245](https://github.com/Artexis10/exomem/issues/245)) ([7e89a3f](https://github.com/Artexis10/exomem/commit/7e89a3f7bff78d7dac8155dfd194624a33193796))


### Bug Fixes

* bound reconcile maintenance work ([#248](https://github.com/Artexis10/exomem/issues/248)) ([46b61ab](https://github.com/Artexis10/exomem/commit/46b61ab30482773be81e29b084042cd33eca01f3))
* exclude nested dot-trash from corpus scans ([#249](https://github.com/Artexis10/exomem/issues/249)) ([c32ec26](https://github.com/Artexis10/exomem/commit/c32ec26c306b86358778452ca69d641b243b6cf3))
* keep doctor SQLite checks filesystem read-only ([#246](https://github.com/Artexis10/exomem/issues/246)) ([62db3a0](https://github.com/Artexis10/exomem/commit/62db3a0d7f5486a62bbfbf7e6d656d2f8b4f446c))
* make deferred embedding replay durable ([#247](https://github.com/Artexis10/exomem/issues/247)) ([567647a](https://github.com/Artexis10/exomem/commit/567647ae82b8c2fe6e14a9ae9d6a11c51d06df7f))
* preserve exact bytes and review access on Windows ([#244](https://github.com/Artexis10/exomem/issues/244)) ([dc55888](https://github.com/Artexis10/exomem/commit/dc5588814de2527f466c6aea4019ba40dfcb18bf))

## [0.23.0](https://github.com/Artexis10/exomem/compare/v0.22.0...v0.23.0) (2026-07-16)


### Features

* add durable continuation checkpoints ([#231](https://github.com/Artexis10/exomem/issues/231)) ([dcf27c5](https://github.com/Artexis10/exomem/commit/dcf27c5cb7cdb3f6dd8a26d4a74be3722fee7328))
* add first-class semantic language ([#232](https://github.com/Artexis10/exomem/issues/232)) ([87db724](https://github.com/Artexis10/exomem/commit/87db72488a54330185e5651f43192bfaea760e09))
* add governed hosted secret handoff ([0b26187](https://github.com/Artexis10/exomem/commit/0b261870e6c24264c72b77e7ca361454ddaa45cd))
* add guarded semantic unit mutation ([#241](https://github.com/Artexis10/exomem/issues/241)) ([34bd057](https://github.com/Artexis10/exomem/commit/34bd057e71437f6038efbc3eb45f753164f2de55))
* add hardened K3s bootstrap ([ebecf2e](https://github.com/Artexis10/exomem/commit/ebecf2e9ccff4b174c3db8a3253b94650fa4e5fa))
* add hosted credential security authority ([7194bae](https://github.com/Artexis10/exomem/commit/7194bae79540555f8d1ef36bdb08c697b7eadf7c))
* add hosted platform and cell charts ([ab525a9](https://github.com/Artexis10/exomem/commit/ab525a934f87ab289a8903dc78d43ce103d6e751))
* add hosted platform operations gates ([68bc982](https://github.com/Artexis10/exomem/commit/68bc982c83e425b72281b8acda78007b9e979f8b))
* add human-readable memory citation guidance ([cf67623](https://github.com/Artexis10/exomem/commit/cf676234a5a44ffdd7cb7ca800599f02d02e14aa))
* add semantic unit context packs ([#242](https://github.com/Artexis10/exomem/issues/242)) ([e889196](https://github.com/Artexis10/exomem/commit/e889196442c34970d7182bc7ef05e8a5f217475a))
* complete hosted runtime packaging contract ([1b91db4](https://github.com/Artexis10/exomem/commit/1b91db4f20b77d8fe3d7c46f7e22f8dc269d7d45))
* complete isolated hosted tenant runtime ([f451d8a](https://github.com/Artexis10/exomem/commit/f451d8a64d093b0aeedb3fc9b669d4e4316449f8))
* complete the hosted private multi-tenant beta ([def4d4b](https://github.com/Artexis10/exomem/commit/def4d4bca9fb29d3046a4541cf3e2060722c4560))
* compose hosted runtime security ([73a4875](https://github.com/Artexis10/exomem/commit/73a4875216460d65fc62623db3456b1d7ab7d24b))
* expose process media product action ([eaea4b7](https://github.com/Artexis10/exomem/commit/eaea4b7af712302aa2b2d868e9e3749446d00851))
* expose semantic recall and creation review ([#240](https://github.com/Artexis10/exomem/issues/240)) ([818bb6f](https://github.com/Artexis10/exomem/commit/818bb6fd37e5a01bcd1e6fbd5481097cb39c2ab3))
* freeze immutable hosted release unit ([89c97b9](https://github.com/Artexis10/exomem/commit/89c97b979a83852e13edd0c9df455edbc459466b))
* **hosted:** complete integrated durability plane ([dbabc6e](https://github.com/Artexis10/exomem/commit/dbabc6e14829457c3128c18ce7c699bce20206c1))
* **hosted:** complete platform operations composition ([d304997](https://github.com/Artexis10/exomem/commit/d304997dd3d4d68de61859966eb501af947b23e6))
* **hosted:** complete private multi-tenant beta infrastructure ([61eec3f](https://github.com/Artexis10/exomem/commit/61eec3fdf62ecfa00d8cb91ba3ea73573eec9242))
* **hosted:** harden the owner-canary deployment path ([#235](https://github.com/Artexis10/exomem/issues/235)) ([5700254](https://github.com/Artexis10/exomem/commit/5700254db0cc4e47f9754c1c4d02811a1ff0eae8))
* **hosted:** implement live provider lifecycle ([48dd56b](https://github.com/Artexis10/exomem/commit/48dd56be2467f9128d868e99a0ea28de1a1c4ad6))
* implement durable hosted provisioner core ([8dd1b08](https://github.com/Artexis10/exomem/commit/8dd1b0818d10ba8c15f52d28677d7cd0dfe79df5))
* implement hosted runtime operator and restore ([719ba29](https://github.com/Artexis10/exomem/commit/719ba29d28bceb8f4439aff6ef0d728efde69939))
* implement hosted transfer v2 runtime ([5b39c7d](https://github.com/Artexis10/exomem/commit/5b39c7dd5ef04e72bea6c7886684ae6d9715c60e))
* implement split-state hosted foundation ([c24420a](https://github.com/Artexis10/exomem/commit/c24420ae2ec1df5919ac69ab0bbbb4926143fa55))
* process media with timestamped transcripts ([1e44642](https://github.com/Artexis10/exomem/commit/1e446424eefba5f60092dfc3dfb5654ed7e1b846))
* reconcile governed media artifacts ([f228434](https://github.com/Artexis10/exomem/commit/f2284343b5d64a076ffcd1149dfec81081c1d434))
* retain actionable media job state ([32369ba](https://github.com/Artexis10/exomem/commit/32369bad6252bd42004dc6d80996124ff5f72c4d))
* scaffold hosted infrastructure delivery ([2d4c450](https://github.com/Artexis10/exomem/commit/2d4c450e3a3a25d153e429a063fd6e09538dd3ed))
* wire automatic media reconciliation ([014fbf1](https://github.com/Artexis10/exomem/commit/014fbf1168a4547d12a73529dc3346a32e7f02c9))


### Bug Fixes

* accept browser safelisted upload preflights ([c255ffb](https://github.com/Artexis10/exomem/commit/c255ffb2dfcd7bc470372d4efa0e8a11b00f0640))
* align memory citation link guidance ([ac2a692](https://github.com/Artexis10/exomem/commit/ac2a692b66681ec4b09eac8195864d10de4eb99e))
* bind Windows batch timestamps to file handles ([5377ce6](https://github.com/Artexis10/exomem/commit/5377ce65d89dac3254584d9e9711cc2cbb5ecc12))
* bound rotating media discovery ([82aa88f](https://github.com/Artexis10/exomem/commit/82aa88f7be4af3ba2293f8183c70391a1304ede0))
* **ci:** canonicalize Terraform validator path ([1fe3cb9](https://github.com/Artexis10/exomem/commit/1fe3cb93418d317701b33d89353bb702bb35351e))
* **ci:** create validator install directory ([c985145](https://github.com/Artexis10/exomem/commit/c985145e385e1efa143fe54b66a3c4597eeb32d2))
* **ci:** install pinned Trivy release artifact ([657ef1c](https://github.com/Artexis10/exomem/commit/657ef1c502de501ce1395e950e0bcc05119f6e62))
* classify hosted command admission per invocation ([d925642](https://github.com/Artexis10/exomem/commit/d925642361026089a9e4ff758e3e9dadf5a8e3ba))
* clean Windows batch stages after failed replace ([6031060](https://github.com/Artexis10/exomem/commit/603106003c4149c2c28a233c2468edc1cba2dc8c))
* close automatic media recovery gaps ([4116aa9](https://github.com/Artexis10/exomem/commit/4116aa921e2a0a91a733e53efb136212b2afe51c))
* close hosted admission escape hatches ([6898181](https://github.com/Artexis10/exomem/commit/689818156e3690442ea7e28498c5e7d2bebbd4b0))
* close hosted platform review blockers ([f9a3cca](https://github.com/Artexis10/exomem/commit/f9a3cca98428a12a44b76d551724a53aaf8e7fc6))
* close hosted runtime admission escapes ([14ecbbf](https://github.com/Artexis10/exomem/commit/14ecbbff0010a21634f1bda4f6c15e0b4a038891))
* close provisioner PostgreSQL safety gaps ([a8fa7ff](https://github.com/Artexis10/exomem/commit/a8fa7ff68851305634bcc1294b68724ea14643bb))
* close supersession staging cleanup gaps ([78ef2c7](https://github.com/Artexis10/exomem/commit/78ef2c7251841fd0fddfe8a245d723a1359895ce))
* compare transcript sidecars by raw bytes ([8bd4532](https://github.com/Artexis10/exomem/commit/8bd453232e41552e11db0760e9a69974c6bf1d04))
* constrain provisioner trusted proxies ([3a78353](https://github.com/Artexis10/exomem/commit/3a783536493f55bdfd6d4a5065f8d6b785743345))
* derive lease selector defaults from leaves ([cafee99](https://github.com/Artexis10/exomem/commit/cafee99f31671dc02d141ed2afad1cae17cc8c04))
* emit scheduler failures on transport errors ([f4edfa2](https://github.com/Artexis10/exomem/commit/f4edfa2e8bcf9b50c4064b39a675df96eb3d1672))
* freeze pod spec during job finalization ([1b4ed16](https://github.com/Artexis10/exomem/commit/1b4ed162071f32493e281b24531e81999aaa6646))
* guard explicit media retries ([d679b29](https://github.com/Artexis10/exomem/commit/d679b291c24643c178cf1fc7e7ed81d7033faf5c))
* harden automatic media reconciliation ([ff1b7fb](https://github.com/Artexis10/exomem/commit/ff1b7fbcfcbb1e0194a9115e5f697d262a370323))
* harden hosted Helm deployment boundary ([42d4bf9](https://github.com/Artexis10/exomem/commit/42d4bf9454ddc4b1ff793c22932c5e5214435217))
* harden hosted platform operations ([32c56ab](https://github.com/Artexis10/exomem/commit/32c56abcb6cfea5c10cf34a1cdbf37669aa77f48))
* harden hosted restore lifetime ownership ([596a138](https://github.com/Artexis10/exomem/commit/596a1385320299f9ca3c7033eaa19510ea2c9f5b))
* harden hosted secret handoff ([6f719a0](https://github.com/Artexis10/exomem/commit/6f719a093c716b4a8eb33c96a60b9d07093ee17b))
* harden media processing outcomes ([13a796b](https://github.com/Artexis10/exomem/commit/13a796b609bb30be4db95bb92fe0b907212c6773))
* harden media reconciliation convergence ([bb9a512](https://github.com/Artexis10/exomem/commit/bb9a512427e8939b8bbf58284aa7fa2cd7a19bbb))
* harden provisioner fencing and leases ([2ea5603](https://github.com/Artexis10/exomem/commit/2ea560364fd29d29f01a3cdcbfe94fa4f1b0ca06))
* harden writer fencing and supersession atomicity ([4c21edf](https://github.com/Artexis10/exomem/commit/4c21edf8d4cfc0ebcd9bcfb1e64afc0760581cb8))
* heal orphan lexical index rows ([bc56ff0](https://github.com/Artexis10/exomem/commit/bc56ff0da91c8972164fa35cd25d841692f7e4c9))
* **hosted:** distinguish expired export requests ([9e27b4c](https://github.com/Artexis10/exomem/commit/9e27b4cba8a1f546d7bf51c4c84abe9aa9ca6324))
* **hosted:** harden provider lifecycle boundaries ([0c5c29e](https://github.com/Artexis10/exomem/commit/0c5c29e845b7474b810291b73fe11306ddba461e))
* **hosted:** tighten integrated release validation ([0915135](https://github.com/Artexis10/exomem/commit/0915135835c066f2e4c753df5fdfed033048ceb5))
* ignore private batch workspaces during retrieval ([7e81131](https://github.com/Artexis10/exomem/commit/7e811318b204edea62189a89572b273277cbf6bf))
* include project registration in supersession batch ([7274ad1](https://github.com/Artexis10/exomem/commit/7274ad10bc304afcc66a72c482c2f08f1124cc99))
* keep frontmatter cache content-fresh ([80eb668](https://github.com/Artexis10/exomem/commit/80eb668c0923777d1aa173c6405aa5aa4df0b2b1))
* keep frontmatter cache content-fresh ([c0efb69](https://github.com/Artexis10/exomem/commit/c0efb6935cc41d4b97a58e991a0fe4e249f07016))
* keep hosted runtime import-safe on Windows ([b085814](https://github.com/Artexis10/exomem/commit/b0858148c9dfe503d79f1f4ee9f7e862d1ce8bbf))
* keep pending sidecar CAS in text hash domain ([cb3167a](https://github.com/Artexis10/exomem/commit/cb3167a894f0db9a71284f4749f8d076515b14b4))
* lock hosted platform admission policy ([95c3c24](https://github.com/Artexis10/exomem/commit/95c3c248ca123e749027025fa94d98c2eaa551e8))
* make export release cleanup replay-safe ([54618b9](https://github.com/Artexis10/exomem/commit/54618b931dec8f0ad053dce48dd80cc36c95c549))
* make supersession atomic ([a423fc0](https://github.com/Artexis10/exomem/commit/a423fc0be46a382ab84da4e67f7632a85dd971d2))
* persist actionable stale transcription failures ([4614964](https://github.com/Artexis10/exomem/commit/46149642c59be93b6b5496a4836ed4a9d2bd7384))
* preserve and govern automatic media processing ([0fbf6de](https://github.com/Artexis10/exomem/commit/0fbf6dedb13dcc5e0f5049108d59af7bd9096d00))
* preserve completed transcripts on media failure ([2c96a66](https://github.com/Artexis10/exomem/commit/2c96a66e971eb807550984dfddf3e54f878b5ab9))
* preserve concurrent transcripts during stale recovery ([3b81a29](https://github.com/Artexis10/exomem/commit/3b81a29e808520539ac163af5e4037c5439be5f3))
* preserve full index retry ledger ([ba69f9c](https://github.com/Artexis10/exomem/commit/ba69f9c7c517bdbcf8b9702691b1535e8f722d06))
* preserve legacy completed media ([48a4534](https://github.com/Artexis10/exomem/commit/48a453497eb3a6c1910ddf7e438332ba47b06f13))
* preserve user ACL inheritance for Windows service writes ([a7cd43a](https://github.com/Artexis10/exomem/commit/a7cd43a951a75512195900b47bd8aabce45001ef))
* prevent uv lockfile drift ([#239](https://github.com/Artexis10/exomem/issues/239)) ([b16e8d4](https://github.com/Artexis10/exomem/commit/b16e8d4854a130d7bbfddde8cd23fdd01ebf1d85))
* probe selected hosted protocol ([6472367](https://github.com/Artexis10/exomem/commit/6472367af041ff38bf0b343a02609c1362b6b9a5))
* reconcile aggregate media retries ([c7c8911](https://github.com/Artexis10/exomem/commit/c7c89113049bccf82cc965b79a6e39a7e2af88a4))
* reconcile malformed completed provenance ([59b8037](https://github.com/Artexis10/exomem/commit/59b80378ee54a1170c4cf1990c45c61d95222958))
* reject abbreviated Ansible secret overrides ([4b83b74](https://github.com/Artexis10/exomem/commit/4b83b74bc3e46d04338454bb1a203ce9986dddcd))
* reject legacy credentials in v2 cells ([278dae6](https://github.com/Artexis10/exomem/commit/278dae67ffbd677a5f5a7d05d39924db464b1de9))
* retry stable transcript commits and surface sidecar conflicts ([4b2cc59](https://github.com/Artexis10/exomem/commit/4b2cc59735a4871a5fd9653bf0dc70e5ef46d7c5))
* scope writer lease to write operations ([7454be5](https://github.com/Artexis10/exomem/commit/7454be574ff226824d7e823bcaa0fef0f5fef1de))
* support guarded batch writes on Windows ([f5fad5a](https://github.com/Artexis10/exomem/commit/f5fad5ae3a5eff3268b9075bdb7afa4f648b2d59))
* verify Windows media identity consistently ([026b552](https://github.com/Artexis10/exomem/commit/026b5522a9ebf4391ca70d8dab57bf821f7f6f41))


### Performance

* index media discovery lookups ([9d463fa](https://github.com/Artexis10/exomem/commit/9d463fad46fa1906d56373ef8aa757abbc767be3))

## [0.22.0](https://github.com/Artexis10/exomem/compare/v0.21.0...v0.22.0) (2026-07-13)


### Features

* **auth:** add durable local session authority ([256160f](https://github.com/Artexis10/exomem/commit/256160fa12ad66ff79538ec2ae1e2c843cc82ff8))
* **auth:** add durable session operator controls ([0c1ee62](https://github.com/Artexis10/exomem/commit/0c1ee627360afd17b12c16e9a7890b2f063f020c))
* **auth:** issue durable local OAuth sessions ([2b0ef8e](https://github.com/Artexis10/exomem/commit/2b0ef8ef3f38562c91afb33875cc944d7cbd09c9))


### Bug Fixes

* **auth:** close durable-session rollout gaps ([18e56be](https://github.com/Artexis10/exomem/commit/18e56be8ba59987c6b4f1deba1671b8465261a56))
* **auth:** close legacy OAuth escape paths ([4f7fec3](https://github.com/Artexis10/exomem/commit/4f7fec35b3c8639ed6ba51df2851ff12ebc38ef8))
* **auth:** close rollout harness verifier gaps ([ae4faa8](https://github.com/Artexis10/exomem/commit/ae4faa8d5cfbecdf8b2b0bd6cf7a069de69c892a))
* **auth:** harden durable session rollout controls ([f95fe0a](https://github.com/Artexis10/exomem/commit/f95fe0a665d56972b25d370504a9fb2e0356dc89))
* **auth:** harden session authority concurrency ([f2a633b](https://github.com/Artexis10/exomem/commit/f2a633b93c25c4f6725ce13e3210dbe5f21d7ef2))
* **auth:** issue durable local MCP sessions ([230a1c5](https://github.com/Artexis10/exomem/commit/230a1c53bbbd92f5ed9c903015a9a278d7e0d6f7))
* **auth:** preserve FastMCP DCR grant compatibility ([f92a35b](https://github.com/Artexis10/exomem/commit/f92a35b661894ee62636783727320199a045e038))
* **config:** load cli dotenv from working directory ([e6cb1bc](https://github.com/Artexis10/exomem/commit/e6cb1bc9f4e839205036247726f4bdc965737ff2))
* **config:** load packaged service dotenv from working directory ([e27766e](https://github.com/Artexis10/exomem/commit/e27766eaeb2394fab999c38698c5be052bc037bd))
* **config:** load service dotenv from working directory ([0404da7](https://github.com/Artexis10/exomem/commit/0404da750da5805da1ed991c5a76e289463f15d6))
* **ha:** complete durable state coordinator contract ([b2f109e](https://github.com/Artexis10/exomem/commit/b2f109e68549526a473608c847bac4ff86df16c7))
* **ha:** reject non-object state bodies ([fd9bbba](https://github.com/Artexis10/exomem/commit/fd9bbbae301544fa85ef8e9275161c08378bcbd4))

## [0.21.0](https://github.com/Artexis10/exomem/compare/v0.20.2...v0.21.0) (2026-07-12)


### Features

* gate HA failover on runtime readiness ([#221](https://github.com/Artexis10/exomem/issues/221)) ([f5aeb8c](https://github.com/Artexis10/exomem/commit/f5aeb8c812d65690e322f5b37a27f54a88de8e2c))

## [0.20.2](https://github.com/Artexis10/exomem/compare/v0.20.1...v0.20.2) (2026-07-12)


### Bug Fixes

* prevent HA replay of MCP tool calls ([#219](https://github.com/Artexis10/exomem/issues/219)) ([4edd81b](https://github.com/Artexis10/exomem/commit/4edd81b07e8324dd6f95a7bcf6384079abe571e1))

## [0.20.1](https://github.com/Artexis10/exomem/compare/v0.20.0...v0.20.1) (2026-07-12)


### Bug Fixes

* make remote MCP sessions restart-safe ([#217](https://github.com/Artexis10/exomem/issues/217)) ([daf8ea3](https://github.com/Artexis10/exomem/commit/daf8ea3700d947476fb13f7aeb11c6361ad7f811))

## [0.20.0](https://github.com/Artexis10/exomem/compare/v0.19.1...v0.20.0) (2026-07-12)


### Features

* add an unauthenticated /health liveness endpoint ([a2573d3](https://github.com/Artexis10/exomem/commit/a2573d370ef95ed814c32faf5646d3cb77da4159))


### Bug Fixes

* accept-relation creates the ## Relations section when a note lacks one ([3fd89f7](https://github.com/Artexis10/exomem/commit/3fd89f765f233ec2a2610e4ae44b4847e1bcdb68))
* enforce append-only immutability regardless of path casing ([3e20a1c](https://github.com/Artexis10/exomem/commit/3e20a1cd2d1ac94ca7a7ab528759bf4a7c28a212))
* enforce the no-confidence-floats / no-decay stance in the writers ([7492c01](https://github.com/Artexis10/exomem/commit/7492c015b46806b2f34a9fc9e73fc70d2fb13a76))
* exclude out-of-KB, readonly, and excluded targets from relation suggestions ([2fa0279](https://github.com/Artexis10/exomem/commit/2fa02793973e50d8f82d5e16fe7633660cc543e8))
* heal reconcile count drift by default via maintain_memory ([009170f](https://github.com/Artexis10/exomem/commit/009170ffb7307513d416c5bb88fa34db36113e6e))
* keep governed writes inside Knowledge Base/ and fail the backstop closed ([6f7245e](https://github.com/Artexis10/exomem/commit/6f7245e62e6bafb29d37b26b638412a629b8558b))
* make MCP mutations retry-safe ([22ab936](https://github.com/Artexis10/exomem/commit/22ab936666d82e395b507444cfcf66abc3ac9f53))
* make MCP mutations retry-safe ([cb0c47a](https://github.com/Artexis10/exomem/commit/cb0c47af757308d429e5167dfac48b60f6e32de1))
* write-governance & lifecycle hardening from the promise audit ([9e057b4](https://github.com/Artexis10/exomem/commit/9e057b45d5cb386c4a6a0f9f6f315ff976708fb9))

## [0.19.1](https://github.com/Artexis10/exomem/compare/v0.19.0...v0.19.1) (2026-07-12)


### Bug Fixes

* preserve Unicode titles and vault integrity ([#211](https://github.com/Artexis10/exomem/issues/211)) ([7a2ae4d](https://github.com/Artexis10/exomem/commit/7a2ae4ded475bbb7255bcd4a25adf264c4e63e13))
* stop forcing OAuth session expiry ([#212](https://github.com/Artexis10/exomem/issues/212)) ([3187fc8](https://github.com/Artexis10/exomem/commit/3187fc84578b220536a895cf6cf3439bd671f8e6))

## [0.19.0](https://github.com/Artexis10/exomem/compare/v0.18.0...v0.19.0) (2026-07-11)


### Features

* **benchmark:** add recall-visibility Exomem-only dimension ([9edff7b](https://github.com/Artexis10/exomem/commit/9edff7b26d534febcdf05be85a13d0650a6b51e4))
* **find:** graph-provenance annotation on typed-lane hits ([36ac75c](https://github.com/Artexis10/exomem/commit/36ac75c80e805f631cc1bee2b4717ddd58211f2b))
* **find:** join typed-graph sidecar token to hot-cache freshness key ([9bddfd5](https://github.com/Artexis10/exomem/commit/9bddfd5ce6fd0a7712a3b48cbcbf3dcd1847675d))
* **find:** typed-graph lane expansion with byte-identical fallback ([3817f00](https://github.com/Artexis10/exomem/commit/3817f002aea65d23996040cf9bfda7c2cc7aac5c))
* **graph:** batch neighbour read API + freshness generation token ([0f7df31](https://github.com/Artexis10/exomem/commit/0f7df31d39aee9e7ec0292decd7b44b775842f36))
* make replicated Exomem one failover-safe connector ([#207](https://github.com/Artexis10/exomem/issues/207)) ([67d7337](https://github.com/Artexis10/exomem/commit/67d7337df8cd63788066131dc44f55fcbaf5dab8))
* **review:** relation-acceptance queue assembly and filtering ([cb4dd07](https://github.com/Artexis10/exomem/commit/cb4dd071e110f82906b930fb0a4ba850e793e4ff))
* **review:** relation-queue command surface (review/accept/triage) ([b8c07d0](https://github.com/Artexis10/exomem/commit/b8c07d029f4ea150e46e8653973cc77ab489036c))
* **studio:** batched relation-acceptance queue panel ([31b058a](https://github.com/Artexis10/exomem/commit/31b058af798421b4ddf6eeb9e5a89d02a39cf7db))


### Bug Fixes

* **find:** expose graph provenance in compact hit serialization ([1111a8e](https://github.com/Artexis10/exomem/commit/1111a8e681a8be0b569bbb2f252080762cb84d52))
* **find:** family precedence before target dedup + vault-scope hybrid expansion ([a61ac8b](https://github.com/Artexis10/exomem/commit/a61ac8b61b765d2ac0cf6d238bc5084e04a09a14))
* **graph:** resolve semantic-block edges + deterministic same-family order ([c8d903a](https://github.com/Artexis10/exomem/commit/c8d903a22bb4a6ca803d1dae7be817ede5e8c7d7))
* **graph:** stop opening a write transaction on read connections ([190c8f7](https://github.com/Artexis10/exomem/commit/190c8f7abcaa1588c288ed0d4da688d4ac3d322f))
* identify coordinator requests through Cloudflare ([#208](https://github.com/Artexis10/exomem/issues/208)) ([7c93fb8](https://github.com/Artexis10/exomem/commit/7c93fb835b316adba630bb31a2472a8b364d4dac))
* normalize piped Worker secrets ([#209](https://github.com/Artexis10/exomem/issues/209)) ([143595f](https://github.com/Artexis10/exomem/commit/143595f7cef2cf21123dda6b10607663eff5e74b))
* **review:** fold candidate evidence into the relation fingerprint ([f814fe4](https://github.com/Artexis10/exomem/commit/f814fe4178083de2bf267e545cf59eaca5a3f036))
* **review:** require fingerprint on accept, re-validate live eligibility ([37f8d04](https://github.com/Artexis10/exomem/commit/37f8d0444143e4a01cfd35e021bb795ca33382de))
* **review:** stop relation-queue generation once limit_pages is reached ([b373fff](https://github.com/Artexis10/exomem/commit/b373ffff86f97592cae4b265bf424aaf4b22cfa7))
* **studio:** hide/disable Inbox+Activation filters in relation-queue mode ([4a193bf](https://github.com/Artexis10/exomem/commit/4a193bf62bba81ba0f15013ccbd3d9e4c257095c))

## [0.18.0](https://github.com/Artexis10/exomem/compare/v0.17.0...v0.18.0) (2026-07-11)


### Features

* add multi-host writer lease ([#201](https://github.com/Artexis10/exomem/issues/201)) ([5b96122](https://github.com/Artexis10/exomem/commit/5b9612282f24922bd1d7a627492b27081847f5d4))


### Bug Fixes

* flush MCP SSE sessions immediately ([#205](https://github.com/Artexis10/exomem/issues/205)) ([4c3a843](https://github.com/Artexis10/exomem/commit/4c3a843afc04301285e7cdf07917cc96db222ad2))
* restore fast reference enrichment ([#204](https://github.com/Artexis10/exomem/issues/204)) ([3c65563](https://github.com/Artexis10/exomem/commit/3c655636558c4ba33a806be3e22352713e50d2f6))

## [0.17.0](https://github.com/Artexis10/exomem/compare/v0.16.2...v0.17.0) (2026-07-11)


### Features

* activate and prove the governed graph ([#198](https://github.com/Artexis10/exomem/issues/198)) ([79fb147](https://github.com/Artexis10/exomem/commit/79fb1476270743fbfe0c41647e7fb362c41f30d9))
* add Epistemic Review Studio ([#200](https://github.com/Artexis10/exomem/issues/200)) ([9ec3805](https://github.com/Artexis10/exomem/commit/9ec3805d49e8fd478a95d6c5fe22561f407849b8))

## [0.16.2](https://github.com/Artexis10/exomem/compare/v0.16.1...v0.16.2) (2026-07-10)


### Bug Fixes

* preserve protected trees during link migration ([#195](https://github.com/Artexis10/exomem/issues/195)) ([f17d139](https://github.com/Artexis10/exomem/commit/f17d139b16a1e1424f8e15723c6082b7f4e00e9e))

## [0.16.1](https://github.com/Artexis10/exomem/compare/v0.16.0...v0.16.1) (2026-07-10)


### Bug Fixes

* render wikilinks for Obsidian vault root ([#193](https://github.com/Artexis10/exomem/issues/193)) ([7becced](https://github.com/Artexis10/exomem/commit/7becced6e9470d5853b922d4f47b007c0cc31906))

## [0.16.0](https://github.com/Artexis10/exomem/compare/v0.15.0...v0.16.0) (2026-07-10)


### Features

* add Epistemic Inbox and typed relations ([#190](https://github.com/Artexis10/exomem/issues/190)) ([751aed1](https://github.com/Artexis10/exomem/commit/751aed1258c0473e6b5ec54cf18083a3cecac45a))
* add governed epistemic relation registry ([#191](https://github.com/Artexis10/exomem/issues/191)) ([cd2163d](https://github.com/Artexis10/exomem/commit/cd2163d7636e9729c1c20afdf698b893eb56c6cc))

## [0.15.0](https://github.com/Artexis10/exomem/compare/v0.14.0...v0.15.0) (2026-07-10)


### Features

* close technical memory gaps ([#182](https://github.com/Artexis10/exomem/issues/182)) ([3a5cb55](https://github.com/Artexis10/exomem/commit/3a5cb55f8f5fa33852437827da794dd8416788c1))
* make multimodal capability resource-bounded by default ([#180](https://github.com/Artexis10/exomem/issues/180)) ([cb388bb](https://github.com/Artexis10/exomem/commit/cb388bbcec36eac64e12a31339dbb8b67ab006c0))

## [0.14.0](https://github.com/Artexis10/exomem/compare/v0.13.0...v0.14.0) (2026-07-09)


### Features

* add one-command native release service bootstrap ([#179](https://github.com/Artexis10/exomem/issues/179)) ([9c663ed](https://github.com/Artexis10/exomem/commit/9c663edb0ff701921ffab393098bc4fc0133ea54))


### Bug Fixes

* validate product command adoption flow ([#176](https://github.com/Artexis10/exomem/issues/176)) ([ff22274](https://github.com/Artexis10/exomem/commit/ff22274b24eaf6a377264ec61380ca32278d7584))

## [0.13.0](https://github.com/Artexis10/exomem/compare/v0.12.0...v0.13.0) (2026-07-09)


### Features

* add epistemic graph sidecar ([e508eac](https://github.com/Artexis10/exomem/commit/e508eac6e40a435e824f99d3aa879c03552a4cbd))
* add epistemic graph sidecar ([021dab9](https://github.com/Artexis10/exomem/commit/021dab9179fdd96187c3548b9976f169df8e9f10))
* add simple command surface ([8b7fd8c](https://github.com/Artexis10/exomem/commit/8b7fd8cc2fc9dbf3c18023872f1b8f28932dbe40))
* redesign product command surface ([#174](https://github.com/Artexis10/exomem/issues/174)) ([c549c50](https://github.com/Artexis10/exomem/commit/c549c50ad34bb58ca2d230b09d24c7499bb84514))
* simplify command surface ([59818dc](https://github.com/Artexis10/exomem/commit/59818dc0236da19747364ca5c7c82e66487d32cc))


### Bug Fixes

* harden mac imports and adoption ([#172](https://github.com/Artexis10/exomem/issues/172)) ([c25f7ab](https://github.com/Artexis10/exomem/commit/c25f7ab0a96779b9f0a1a0a05355f83cc36026f1))

## [0.12.0](https://github.com/Artexis10/exomem/compare/v0.11.0...v0.12.0) (2026-07-07)


### Features

* **deploy:** add CUDA container setup path ([e533570](https://github.com/Artexis10/exomem/commit/e5335707edcd796faeeae735b5744a7f11ac5096))
* **hooks:** add install health check ([ccb6f17](https://github.com/Artexis10/exomem/commit/ccb6f1790263751a678d4fec23cc8d4d21636d0e))
* **hooks:** support Codex install target ([#148](https://github.com/Artexis10/exomem/issues/148)) ([f3d1e41](https://github.com/Artexis10/exomem/commit/f3d1e4166f967d02b0af3300489f9e9e284200f5))
* **resource:** complete low-interrupt quiet mode ([#140](https://github.com/Artexis10/exomem/issues/140)) ([7153f10](https://github.com/Artexis10/exomem/commit/7153f101cbeb0fdf8ed992074a36521a07cdc821))


### Bug Fixes

* **hooks:** suppress retrieval nudge on control prompts ([#142](https://github.com/Artexis10/exomem/issues/142)) ([d93d856](https://github.com/Artexis10/exomem/commit/d93d856aacc51814d4b5309abc8a421f853e5071))

## [0.11.0](https://github.com/Artexis10/exomem/compare/v0.10.0...v0.11.0) (2026-07-06)


### Features

* **agent:** add portable bootstrap contract ([baea674](https://github.com/Artexis10/exomem/commit/baea674a16f2919bf276b485e13464725ab93713))

## [0.10.0](https://github.com/Artexis10/exomem/compare/v0.9.0...v0.10.0) (2026-07-06)


### Features

* **compute:** CPU-default device policy + quiet/normal/performance modes (PR1: idle-VRAM kill) ([#130](https://github.com/Artexis10/exomem/issues/130)) ([452a558](https://github.com/Artexis10/exomem/commit/452a5582ccdf7cd8152aa7b435f18cfd87d0eec2))
* **compute:** exomem mode CLI + live switch + GPU-detection prompt (PR4) ([#134](https://github.com/Artexis10/exomem/issues/134)) ([e97ae7c](https://github.com/Artexis10/exomem/commit/e97ae7c95a26bb71e87fc90f42c5b2b3d8104a7d))
* **compute:** extend CPU-default device policy to ASR + diarizer + bulk-index (PR2) ([#132](https://github.com/Artexis10/exomem/issues/132)) ([e611610](https://github.com/Artexis10/exomem/commit/e611610dba445b2f90346e8e4437811ee45f9a3b))
* **compute:** idle-unload subsystem — reclaim resident models after N idle minutes (PR3) ([#133](https://github.com/Artexis10/exomem/issues/133)) ([0a49d45](https://github.com/Artexis10/exomem/commit/0a49d45370f15f610419349810ae6d6406aa50c3))
* **compute:** reranker off/configurable + lite profile + compute-knob docs (PR5) ([#135](https://github.com/Artexis10/exomem/issues/135)) ([e6c1fe2](https://github.com/Artexis10/exomem/commit/e6c1fe2df20f7bc10b390c493816e8709fcc9150))


### Bug Fixes

* **compute:** machine-wide config path so the service + CLI share it — cross-user live-switch (PR6) ([#136](https://github.com/Artexis10/exomem/issues/136)) ([b89deb8](https://github.com/Artexis10/exomem/commit/b89deb8c50849d3495e4a21374ab6d911fc7b534))

## [0.9.0](https://github.com/Artexis10/exomem/compare/v0.8.0...v0.9.0) (2026-07-05)


### Features

* **log:** size-triggered log.md rotation into _archive/logs/ ([a20caa0](https://github.com/Artexis10/exomem/commit/a20caa0dc573745f2d5833a7f6631e14e53e29a2))
* **vecstore:** numpy is the default vector backend; sqlite-vec becomes explicit opt-in (OpenSpec: make-sqlite-vec-opt-in) ([#128](https://github.com/Artexis10/exomem/issues/128)) ([ee5e744](https://github.com/Artexis10/exomem/commit/ee5e7446fee122f0de1b5dc93546d5eef0f91641))


### Bug Fixes

* **ci:** regenerate stale capabilities doc; generator writes LF ([ade69c6](https://github.com/Artexis10/exomem/commit/ade69c694b6dade896d85268a1ebdf6e7d9ae7f0))
* **freshness:** canonicalize event-path registry keys — Windows 8.3 aliases dropped live notes from event-maintained indexes ([#129](https://github.com/Artexis10/exomem/issues/129)) ([5f29525](https://github.com/Artexis10/exomem/commit/5f29525656fae928af914c62298b3bef577ee706))
* **indexes:** excluded scan dirs stay excluded on the incremental paths ([dca70d5](https://github.com/Artexis10/exomem/commit/dca70d56b05bda040f5bf33c11d14bdb2aa3b9ea))
* PyPI SETUP-LOCAL link + hooks recognise the renamed `exomem` tools ([#118](https://github.com/Artexis10/exomem/issues/118)) ([00c00d2](https://github.com/Artexis10/exomem/commit/00c00d2cccdd4714a8f689d9d62164c0a3fffb44))
* **scripts:** install-service no-UAC grant failed silently while claiming success ([b672efa](https://github.com/Artexis10/exomem/commit/b672efaae592c11b7b04e872fbde64c4655cb06a))
* **writers:** reuse the shared freshness-checked WikilinkResolver instead of rebuilding per write ([8459def](https://github.com/Artexis10/exomem/commit/8459defc8a06e538b5f4187ca873d4c1197332ff))


### Performance

* **claims:** key the claim cache on the shared write-generation token ([#127](https://github.com/Artexis10/exomem/issues/127)) ([a04bcf7](https://github.com/Artexis10/exomem/commit/a04bcf7f2ad667275ac617bfb87291c7d29c78c3))
* **embeddings:** key the matrix caches on a write generation, not the WAL-checkpoint mtime ([#125](https://github.com/Artexis10/exomem/issues/125)) ([07e23cf](https://github.com/Artexis10/exomem/commit/07e23cf9645867bef0be9fdcf9a8540a9c5f2219))
* **embeddings:** numpy-lite — the matrix cache holds no chunk text ([557dcf9](https://github.com/Artexis10/exomem/commit/557dcf9b13cb1b1f8bdf6b54f7677c0e115abd82))
* **freshness:** reconcile dispatches the drift delta through the event fan-out ([#124](https://github.com/Artexis10/exomem/issues/124)) ([ecca095](https://github.com/Artexis10/exomem/commit/ecca09516d59ff1a3d6cba6ee2b2409eaa60ac98))
* **lexstore:** heal from the freshness registry, not a filesystem walk ([#122](https://github.com/Artexis10/exomem/issues/122)) ([5b887e5](https://github.com/Artexis10/exomem/commit/5b887e580f9e4664dd4a67344ce5161f6bcf0acf))
* **lexstore:** incremental heal — patch only drifted rows, not a full O(corpus) rebuild ([#121](https://github.com/Artexis10/exomem/issues/121)) ([5415c3d](https://github.com/Artexis10/exomem/commit/5415c3daf326970d9330291575e909611832d327))
* **lexstore:** route the _walk_matches_rows verify path through the registry too ([#123](https://github.com/Artexis10/exomem/issues/123)) ([d579df0](https://github.com/Artexis10/exomem/commit/d579df00c0ea3d29f09376356ca0d63348ff2f47))
* **note:** overlap the two corpus-aware passes; add suggestions= knob (default ON) ([eef4523](https://github.com/Artexis10/exomem/commit/eef4523a3b08232e77925b8251376ae575f97067))
* **yaml:** parse frontmatter via libyaml CSafeLoader (measured 6.9x) ([e3909ab](https://github.com/Artexis10/exomem/commit/e3909ab2e53377ae1e0e488538456b10966deb67))

## [0.8.0](https://github.com/Artexis10/exomem/compare/v0.7.0...v0.8.0) (2026-07-04)


### Features

* configurable governed-folder name via EXOMEM_KB_DIRNAME ([#116](https://github.com/Artexis10/exomem/issues/116)) ([9fade24](https://github.com/Artexis10/exomem/commit/9fade241a896ae2837ccb4dc389ae0a99d69c11d))

## [0.7.0](https://github.com/Artexis10/exomem/compare/v0.6.0...v0.7.0) (2026-07-04)


### Features

* **skill:** exomem rename + self-personalizing, markdown-first, single-sourced skill ([#114](https://github.com/Artexis10/exomem/issues/114)) ([91e3c66](https://github.com/Artexis10/exomem/commit/91e3c66eb4a9b30c988807c2650fa54a8607c7c9))

## [0.6.0](https://github.com/Artexis10/exomem/compare/v0.5.0...v0.6.0) (2026-07-04)


### Features

* **bench:** per-lane latency-vs-scale curve + regression gate + golden set 9→26 ([e3f77f6](https://github.com/Artexis10/exomem/commit/e3f77f6dbda0272d4df901f59f3a1c85d9524392))
* FTS5 lexical backend — indexed bm25/keyword lanes + graph-lane scaling fix (OpenSpec: add-fts5-lexical-backend) ([#113](https://github.com/Artexis10/exomem/issues/113)) ([ba846a6](https://github.com/Artexis10/exomem/commit/ba846a60b37a913daa397c1801346be8d26c5c9c))
* sqlite-vec vec0 vector backend inside the embedding sidecars (OpenSpec: add-sqlite-vec-backend) ([#111](https://github.com/Artexis10/exomem/issues/111)) ([40fc0dd](https://github.com/Artexis10/exomem/commit/40fc0dd1b0b87bc31abd776350ef3fbd41281227))

## [0.5.0](https://github.com/Artexis10/exomem/compare/v0.4.1...v0.5.0) (2026-07-03)


### Features

* add-tunnel-hostname.ps1 — alias a second hostname onto a live tunnel ([c27c74e](https://github.com/Artexis10/exomem/commit/c27c74e5d7107f331fca1a6e199963d10729a721))
* claim-level contradiction hygiene (proximity -&gt; polarity), off by default ([681ed16](https://github.com/Artexis10/exomem/commit/681ed16a7a3d17e3fc072e01b430b6f48ae38b66))
* event-maintained freshness + inbound index — kill the per-request vault walk ([#96](https://github.com/Artexis10/exomem/issues/96)) ([6dc883c](https://github.com/Artexis10/exomem/commit/6dc883c24040542062258fa6149ad071bc0c5e96))
* exomem E monogram — brand the MCP icon + serve a domain favicon ([88e11f5](https://github.com/Artexis10/exomem/commit/88e11f5fdb7c99ad50896a8ac590f5eabe10a07a))
* exomem setup --remote guided remote-connector wizard ([e161b50](https://github.com/Artexis10/exomem/commit/e161b50edba578c7df90c8c64676bc27bdca729c))
* first-class macOS GPU acceleration — MPS embeddings + mlx-whisper ASR ([#95](https://github.com/Artexis10/exomem/issues/95)) ([f5e69ab](https://github.com/Artexis10/exomem/commit/f5e69ab2c18582baec6b60e9063c014442ed13e3))
* golden retrieval regression gate + silent-degradation alarm ([55e61fd](https://github.com/Artexis10/exomem/commit/55e61fd99dbd4c7f5b0d9519b33c04cb88314a58))
* one-line macOS/Linux bootstrap script (scripts/install.sh) ([bd9e2c3](https://github.com/Artexis10/exomem/commit/bd9e2c34fb14d00bc215638ba3a40fd81bef9648))
* opt-in retrieve-and-inject hook (KB_RETRIEVE_INJECT) ([#99](https://github.com/Artexis10/exomem/issues/99)) ([7dad3ae](https://github.com/Artexis10/exomem/commit/7dad3ae8761f84cd36fa50434c2479a2e33904ac))
* opt-in whole-vault semantic index (EXOMEM_INDEX_SCOPE) ([8b9e89e](https://github.com/Artexis10/exomem/commit/8b9e89e649ffdc06af212891c5bdfa552a824d68))
* publish reproducible retrieval benchmark report ([#100](https://github.com/Artexis10/exomem/issues/100)) ([d783a87](https://github.com/Artexis10/exomem/commit/d783a87ae7409601ee7d818b4caa0bc7c9fabdad))


### Bug Fixes

* **find:** a missing embeddings extra is a deployment shape, not a degradation ([cd10117](https://github.com/Artexis10/exomem/commit/cd101176ffb851dc6d3605b161aaa46a6f9c7d58))
* harden backfill --retime — warm bge before diarization, never strip speaker labels ([#97](https://github.com/Artexis10/exomem/issues/97)) ([c4950b8](https://github.com/Artexis10/exomem/commit/c4950b83a968984ed1ae19b96ecd53c50ddd84ef))


### Performance

* event-maintain the wikilink resolver so the graph lane stays warm ([20b4a31](https://github.com/Artexis10/exomem/commit/20b4a3122c50652245675419b53a5f37e4367000))
* **find:** decouple vector-lane latency from sidecar write churn ([#93](https://github.com/Artexis10/exomem/issues/93)) ([bbe9ec6](https://github.com/Artexis10/exomem/commit/bbe9ec68b8568f8e303128b7fd477b8ffe749742))
* run bge/CLIP in fp16 on Apple Silicon (MPS) ([#104](https://github.com/Artexis10/exomem/issues/104)) ([8552835](https://github.com/Artexis10/exomem/commit/85528357506a952b94527a9358db3a4306116fac))
* warm an encode at boot so the first query doesn't pay kernel compile ([#101](https://github.com/Artexis10/exomem/issues/101)) ([420e1c4](https://github.com/Artexis10/exomem/commit/420e1c4a74dfb47cf385cd57e6b34dfcb4f4b9a7))

## [0.4.1](https://github.com/Artexis10/exomem/compare/v0.4.0...v0.4.1) (2026-07-02)


### Bug Fixes

* diarization soft-fail boundary guard + thread vault_root to named attribution ([c5bc82c](https://github.com/Artexis10/exomem/commit/c5bc82c3667b317799c5a66fe93a68a88ab8f0a7))

## [0.4.0](https://github.com/Artexis10/exomem/compare/v0.3.0...v0.4.0) (2026-07-02)


### Features

* Docker distribution — lean/ml images, compose with tunnel profiles, gated GHCR publish ([#90](https://github.com/Artexis10/exomem/issues/90)) ([88286b2](https://github.com/Artexis10/exomem/commit/88286b2d91c80914def999db894aa7d56bfdd5cb))
* lexical-first instant start — non-blocking boot, background warm, readiness defer gates ([#86](https://github.com/Artexis10/exomem/issues/86)) ([3e42418](https://github.com/Artexis10/exomem/commit/3e424183c539de851684bb7dd373963e35e7ed89))
* packaged `exomem demo` + wheel-path onboarding gate — prove value in 30 seconds ([#87](https://github.com/Artexis10/exomem/issues/87)) ([8056308](https://github.com/Artexis10/exomem/commit/8056308bcf7e533f98a19c5cbb3a76c7135edffa))
* remote connector quickstart — doctor --probe, ngrok no-domain path, ingress docs rework ([#89](https://github.com/Artexis10/exomem/issues/89)) ([33084b0](https://github.com/Artexis10/exomem/commit/33084b07f354458be0d9e472a786494053c76417))
* semantic video segments — timed transcripts, fused topic segmentation, transcript_match_at ([#88](https://github.com/Artexis10/exomem/issues/88)) ([5561ec1](https://github.com/Artexis10/exomem/commit/5561ec159929e4301ca57bb09b6b3913d344232c))


### Bug Fixes

* **cli:** first-run polish — entry points target exomem, warm names the missing extra ([#91](https://github.com/Artexis10/exomem/issues/91)) ([c7971f1](https://github.com/Artexis10/exomem/commit/c7971f1d421eb993281bdba2a05fa70b1fb1db8f))

## [0.3.0](https://github.com/Artexis10/exomem/compare/v0.2.1...v0.3.0) (2026-07-02)


### ⚠ BREAKING CHANGES

* canonical import name is exomem and canonical env prefix is EXOMEM_*. kb_mcp imports and KB_MCP_* env vars remain supported aliases.
* `get` no longer returns `content` by default; pass include_raw=true for the raw file text. `body`, `frontmatter`, `content_hash`, and `mtime` are unchanged.

### Features

* `exomem setup` — one-command guided local onboarding ([9a679e4](https://github.com/Artexis10/exomem/commit/9a679e4c209fed914006535e7824c079df909499))
* complete the exomem rename — package, env vars, docs, with permanent kb_mcp compatibility ([#81](https://github.com/Artexis10/exomem/issues/81)) ([9f30990](https://github.com/Artexis10/exomem/commit/9f30990e2201f3cdad27002195a73ce0ef6b8ea2))
* find perf overhaul, opt-in usage-aware ranking, get payload dedup ([2e9f753](https://github.com/Artexis10/exomem/commit/2e9f75374f9cbd7e66bfa22b9e73aaa5077114aa))
* find timing diagnostics, compact detail, hot cache, watcher echo suppression ([4d3d51a](https://github.com/Artexis10/exomem/commit/4d3d51af0999c5e6b6be5364802708efffb26dbf))
* get_video_frames — on-demand inline video keyframes over MCP ([1c0294e](https://github.com/Artexis10/exomem/commit/1c0294e6ca9eac58675e5e31910e289f3eb1ffeb))
* make diarization first-class — rediarize backfill, boot readiness line, truthy env gate ([6f6978b](https://github.com/Artexis10/exomem/commit/6f6978bd53e90f489a1c451064276c7ae878c758))
* read-only vault `overview` op — bounded structure report ([34373aa](https://github.com/Artexis10/exomem/commit/34373aaf63ceaef270a49201ae78c73175d9242a))
* video scene detection + persisted, OCR'd scene frames ([#80](https://github.com/Artexis10/exomem/issues/80)) ([4a009db](https://github.com/Artexis10/exomem/commit/4a009dbf19d988dbefe30f330e81f724010845b8))


### Bug Fixes

* re-promote legacy KB_MCP_* env vars after server-side load_dotenv ([#82](https://github.com/Artexis10/exomem/issues/82)) ([473cef7](https://github.com/Artexis10/exomem/commit/473cef799960e9c28cd4d6fb57b413eb8b802caa))

## [0.2.1](https://github.com/Artexis10/exomem/compare/v0.2.0...v0.2.1) (2026-07-01)


### Bug Fixes

* sync package version for release artifacts ([5a3b75b](https://github.com/Artexis10/exomem/commit/5a3b75b0e67c9d244a8fecff6c7960d898a08a89))

## [0.2.0](https://github.com/Artexis10/exomem/compare/v0.1.0...v0.2.0) (2026-07-01)


### Features

* rename project to exomem ([74cb3a0](https://github.com/Artexis10/exomem/commit/74cb3a035a7b009c4b720cc53b3e7c72feda2a5f))

## 0.1.0 (2026-07-01)

### Features

* initial public source release baseline
