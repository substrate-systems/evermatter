# Design: the pictures of a saved page

## Context

A page save fetches one HTML file, reads its main text and files both as one Source. The HTML names each picture by address. The text step drops the pictures and their alternative texts.

A link to a file is kept by the `direct-http` route when a row of `link-providers.yaml` names its type and its first bytes agree. PDF, office and audio files have such rows. An image has none, so the fallback row keeps only the link.

## Goals / Non-Goals

**Goals**

- A person or an agent can see from a saved page which pictures its file names, and what each was said to show.
- One more call keeps a picture that matters, on a personal server and on Cloud.

**Non-Goals**

- Saying that a page has no pictures, or that the section is complete. See D2.
- Keeping all pictures of a page with one call. See D4.
- Backgrounds, icons, videos and sounds.
- Pictures of a post that the public-page reader gives. That reader has its own route for files.

## Decisions

### D1. The section

The text of a saved page ends with a section of the service that begins with a fixed line, "Pictures on this page". It is made from the HTML that the save has fetched. It has one line for each picture: its words, when it has any, and its address. The text then begins with one line of the service: how many pictures are named, and that they stand at the end of this text. A long text is read in parts, so without that line the first part would not show that there is a section. When no picture is found, both are absent.

**Where the service looks.** In the one element among `article`, `main` and elements with the role `main` that holds the most text, when that is at least half of the text of the whole page. Otherwise it looks in the whole body. Some pages mark only a small part as `main`, and then the pictures stand outside it.

**What counts.** Every `img` element there with an address of its own. Only two kinds are left out: one without a caption that states a side below 100 pixels, which is an icon or a tracking pixel, and one whose address leads back to the page. An SVG file counts like any other. Two elements with one address count once.

**The order.** First the pictures with words, then those without, each group in the order of the page. The words are the caption, or else the alternative text. A picture without words keeps its line, because the address often says what it shows, and the agent needs the address to keep it. Nothing is left out because it has no words: on a page of charts that can be all of them.

**Which address.** The widest that `srcset` names, for the element or its `picture` parent, else the one that a lazy loader keeps in `data-src` or `data-srcset`, else `src`, made absolute against the page. An address in `srcset` can itself hold commas, so the list is read by the rule of the HTML standard. A width above 4,096 pixels is passed over when a smaller one is offered, so that the named file stays one that can be kept. An address that is not `https` or has more than 2,048 characters cannot be saved by link. Its picture is named by its words alone, and gets no line when it has none.

**Bounds.** At most 500 lines, and 2,000 characters for the words of each. Both only stop a runaway page: an article has far fewer pictures, and a description of a chart is shorter. What the whole section can take is the room that the page's own text leaves under the bound on supplied text (next paragraph). A caption that several pictures share stands whole at the first of them, and with its first 100 characters at the others, so that it does not take the room of their addresses. At most 2,000 addresses are read, first those of pictures with words. What is left out first are the pictures without words, and the first line says that more were found. The work grows in step with the size of the page.

**The page's text comes first.** The bound on supplied text is checked for the main text alone. The section is cut to the lines that still fit, and the first line of the text gives the number that it then names. When no line fits, both are left out. The section never costs a page its text.

The words are the site's. Each is written as plain text on one line, with the marks that open a heading, a link or a section written out. Each address stands as text and not as a link of ours.

*Rejected: a mark at the place of each picture in the text.* The place depends on what the extractor keeps, so a mark could stand at the wrong paragraph.

*Rejected: the extractor's own option for images.* It reads neither `srcset` nor the caption, and its authors call it experimental.

### D2. The section says what was found, and nothing else

The service reads one HTML file. A picture can also come from a script, a frame, a style or a drawing in the page's own code, and an empty element in the file can be the place where a script draws a chart. So the service cannot know that a page has no pictures, or that the kept file holds a drawing. It says neither. It names what it found and gives no other number.

A page without the section was saved earlier, was too large to read, or had nothing that the rule finds. The page does not say which. An agent must conclude nothing from it, and the tool text and the skill say so.

**A page without a main text** is kept as a link today. It is often one large picture, so the first line and the section go into the text of that link's Source, after the person's note. A page that was kept as a link before this change stays as it is when it is saved again.

*Rejected: counts of drawings and the word "none".* An element that looks like a drawing can be an icon, a placeholder or an empty container. A wrong "the file holds it" costs the person the chart.

*Rejected: a field that records whether somebody looked.* It answers a question that no agent needs: with or without it, the page may have a picture that is not named.

### D3. One row for image files

`link-providers.yaml` gets a row `image-file` with the types JPEG, PNG, GIF and WebP, the route `direct-http`, the size bound of 25 MB and the first bytes of each type. The states for the three deployments are those of the PDF row. The fetch itself stays as it is: each call carries one address, so the site's rules, the address checks, the robots file, the reservation and the permit on Cloud apply as for a PDF.

The declared type picks the row, as for every file. For this row the first bytes then choose the type and the ending of the file name, because sites often name one image type and send another. Bytes that fit none of the four are not kept. A WebP file begins with `RIFF` like other formats, so its signature is its own name at the eighth byte, which the format of the row already allows.

**The order on Cloud.** The broker reads the same rows. A broker without this one stages nothing for an image, and the cell would then blame the site. So the broker ships before the cells, as for every new row.

Where the deployment reads the words on pictures, the kept file gets them as any other saved picture does. The default kind is `webpage-snapshot`, the kind of the page it came from.

A picture saved this way is a Source of its own. It goes when the person removes it, and not with the page.

An SVG file gets no row, because it can hold script. Its line in the section keeps its words.

*Rejected: a new kind for pictures.* It would change the vocabulary of every memory for a default that the caller can set.

### D4. Why not all pictures with one call

That needs a job, a record, a pointer field, a bound on hosts and on bytes, a rule for a job that stops halfway, a rule for removal, and permits for several addresses on Cloud. It also breaks the promise to sites that one request fetches one item. The section names each picture, so an agent can save the one that the question needs. When people often save many pictures of one page, a change of its own can weigh that.

### D5. What a reply says

When the save named pictures, its reply says how many, and that they are not kept. Otherwise it says nothing about pictures. A repeat save of a stored page reads nothing and adds nothing: the page's own text answers, in every later chat.

### D6. What the agent is told

When the question is about something that only a picture shows, such as a chart, or when the person wants it kept, save that picture by the address in the section. Give it a title that says what it shows, and name the page in `why`. An SVG cannot be saved this way: say so. Otherwise say, when it matters, that the page has pictures that are not kept. Never say that a page has no pictures because its text names none, or that the one the person asks about does not exist: say that the saved page does not name it, and offer to look at the page itself.

## Risks / Trade-offs

- **The section can name a decoration, and it can miss a picture.** A wrong line costs nothing, because the HTML file stays. A missed picture is the reason why the section claims no completeness.
- **Up to 500 lines of addresses stand in a page's text, where a search can meet them.** They stand at the end, under their own first line. A page with that many pictures is rare, and the bound on supplied text holds for it as for any page.
- **A picture that nobody saves is still lost when its address stops answering.** This is a choice. A page can name dozens of pictures, and the service cannot tell a chart from a portrait without fetching each. Fetching all of them would mean dozens of requests to a site for one save, against the promise that one request fetches one item. So the page keeps the words and the address, and the agent or the person saves the picture that matters.
- **Sites often serve pictures from another host.** A rule for a site then does not name the host of its pictures. The checks for that host hold, and the owner can turn it off by name.
- **A site may serve its pictures only to its own pages.** The save then says that the file could not be fetched, and the person can add a file of their own.
- **Pictures are works of others.** They are kept for the owner, as the page's HTML is, and are published nowhere.

## Migration

None.
