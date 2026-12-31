# Species

The Species panel shows which plants and animals have been seen near a place, and where any one of them
has been seen, as dots on the map. It answers questions like "what is this tree?": look up the candidates,
and skip the ones whose range is a hundred miles away.

The sightings are iNaturalist's research-grade observations, downloaded once per region and kept on your
WROLPi. Everything works offline.

## Getting Species

Species are downloaded per map region, the same regions as the maps, or all at once with **Planet (every
region)**.

![The Species section of the Manage tab](species-manage.png)

> To download a region's species, go to **Map**, then **Manage**, find the **Species** section, and click
> **Subscribe** beside the region.

| Column | Meaning |
|---|---|
| Size | The download's size; an estimate (`~`) until it is downloaded. A region is 1–150 MB. |
| Downloaded | The date of the iNaturalist data you have. |

- A subscription checks for new data every month, and replaces the region's data when there is newer.
  You can follow the download on the **Downloads** page.
- **Unsubscribe** stops the updates. The region's species stay on your WROLPi.
- **Delete** removes the region's species.
- **Planet (every region)** is every region in one download (about 1 GB). When you have it, WROLPi uses it alone
  and ignores any region you also downloaded, so nothing is counted twice.

Each download is checked against a signature before it is used. The files are kept in the `inat` folder of
your map directory.

## The Species Panel

> To open the panel, click the 🌿 button on the right side of the map.

![Species seen near the middle of the map](species-panel.png)

The panel lists the species seen near the middle of the map. Move the map and the list follows it.

- **Search by name**: type any part of a common or scientific name (`aspen`, `populus trem`). Every word
  you type must start a word of the name. A species' other English names are searched too: `monarch` finds the
  Monarch Butterfly, and `redbreast` finds the American Robin.
- **Group**: only plants, birds, mammals, reptiles, amphibians, ray-finned fishes, insects, arachnids,
  mollusks, fungi, or everything else.
- **Within**: how far from the middle of the map counts as nearby: 10, 30 or 100 km.

Each species shows how many times it was seen nearby. The species seen most nearby come first. When you
search by name, species that match but have not been seen nearby are still listed, greyed out and marked
**Not nearby**.

The Species panel and the [fallout simulator](fallout.md) use the same place on the map; opening one
closes the other.

## A Species' Range

> To see where a species has been seen, click it in the list.

![The range of giant sequoia](species-range.png)

Every place the species has been seen is drawn as a dot.

- Zoomed out, each dot is a square about 11 km (0.1°) across that has at least one sighting.
- Zoomed in (zoom 7 and closer), each dot is a square about 2 km (0.02°) across, and only sightings with an
  exact location are used. A species with no exact locations keeps its larger dots.
- **Zoom to range** fits the map to the group of dots nearest the middle of the map. A species planted far from
  home (giant sequoias in Britain, say) zooms to wherever you are looking; the dots elsewhere are still drawn.
- **Back** returns to the list and removes the dots.

The panel also shows:

- the species' other English names ("Also called…")
- a bar for each month of the year: how often it was seen that month, all years together. It shows when a plant
  flowers, when a bird passes through, or when a mushroom comes up.
- how many times it was seen in the regions you downloaded, and in how many places.

### What Else Was Seen Here

> To see what was seen at a place in a species' range, click one of its dots.

![A dot's popup](species-popup.png)

The popup is about the square of the map (about 11 km across) that the dot is in:

- how many times the species was seen in that square
- the months it was seen there
- the other species seen in that square, the most seen first. Click one to show its range instead.

### Reading About a Species

If you have an English Wikipedia Zim, **Read in Wikipedia** opens the species' article in it. WROLPi
picks the most complete Wikipedia you have (maxi, then nopic, then mini). If your Wikipedia does not have
an article for the species, the panel offers a search for its scientific name instead. Without any
Wikipedia, it links to the [Zim](../zim/index.md) downloads.

## What the Dots Mean

- **Research grade**: iNaturalist counts an observation as research grade when it has a date, a location
  and a photo or sound of a wild organism, and the iNaturalist community agrees on its species. Only those
  are included.
- **Dots are approximate.** iNaturalist hides the exact location of threatened species, and of any
  observation whose observer asks it to, by moving it somewhere within an area about 20 km across. These
  sightings count in the larger dots and in the totals, but not in the zoomed-in dots. A sighting whose
  location is only known to within 5 km counts the same way.
- **No dot is not proof of absence.** A dot means someone photographed the species there. Remote places
  have few observers, so a species can live where no dot is drawn.
- **Only the regions you downloaded are searched.** A species' range stops at the edge of your regions;
  subscribe to the neighboring regions to see more.

## Credits

Observations: iNaturalist contributors, iNaturalist Research-grade Observations
([doi:10.15468/ab3s5x](https://doi.org/10.15468/ab3s5x)), CC BY-NC 4.0. Common names: iNaturalist.
Wikipedia articles: Wikidata.
