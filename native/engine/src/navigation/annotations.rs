// Invisible internal links, added to a page as part of an incremental update.
use anyhow::{bail, ensure, Result};
use lopdf::{dictionary, Dictionary, IncrementalDocument, Object, ObjectId};

type Rect = [f32; 4];

// Objects already overridden by this update win over the previous revision.
fn object(inc: &IncrementalDocument, id: ObjectId) -> Option<&Object> {
    inc.new_document
        .objects
        .get(&id)
        .or_else(|| inc.get_prev_documents().objects.get(&id))
}
fn resolve<'a>(inc: &'a IncrementalDocument, mut value: &'a Object) -> Option<&'a Object> {
    for _ in 0..32 {
        match value {
            Object::Reference(id) => value = object(inc, *id)?,
            _ => return Some(value),
        }
    }
    None
}
fn page_dict(inc: &IncrementalDocument, id: ObjectId) -> Result<&Dictionary> {
    match object(inc, id) {
        Some(Object::Dictionary(d)) if matches!(d.get(b"Type"), Ok(Object::Name(n)) if n == b"Page") => {
            Ok(d)
        }
        _ => bail!("頁面物件無效"),
    }
}
fn link_rect<'a>(inc: &'a IncrementalDocument, annot: &'a Object) -> Option<Rect> {
    let Object::Dictionary(dict) = resolve(inc, annot)? else {
        return None;
    };
    if !matches!(resolve(inc, dict.get(b"Subtype").ok()?)?, Object::Name(n) if n == b"Link") {
        return None;
    }
    let Object::Array(rect) = resolve(inc, dict.get(b"Rect").ok()?)? else {
        return None;
    };
    let rect = rect
        .iter()
        .map(|n| match resolve(inc, n) {
            Some(Object::Integer(n)) => Some(*n as f32),
            Some(Object::Real(n)) => Some(*n),
            _ => None,
        })
        .collect::<Option<Vec<f32>>>()?;
    // PDF allows any two opposite corners.
    let [a, b, c, d]: Rect = rect.try_into().ok()?;
    Some([a.min(c), b.min(d), a.max(c), b.max(d)])
}
// Shared edges do not count, only a common area.
fn overlaps(a: &Rect, b: &Rect) -> bool {
    a[0].max(b[0]) < a[2].min(b[2]) && a[1].max(b[1]) < a[3].min(b[3])
}
/// Adds one link per `([left, bottom, right, top], target page)` and returns how
/// many were added. Links overlapping an existing or earlier one are skipped.
/// On error, or when nothing is added, the update is left untouched.
pub(super) fn append(
    inc: &mut IncrementalDocument,
    page: ObjectId,
    links: &[(Rect, ObjectId)],
) -> Result<usize> {
    let mut dict = page_dict(inc, page)?.clone();
    let mut annots = match dict.get(b"Annots") {
        Err(_) => vec![],
        Ok(value) => match resolve(inc, value) {
            Some(Object::Null) => vec![],
            Some(Object::Array(v)) => v.clone(),
            // Replacing an unreadable array could drop the reader's annotations.
            _ => bail!("頁面註解無效"),
        },
    };
    let mut used: Vec<Rect> = annots.iter().filter_map(|a| link_rect(inc, a)).collect();
    let mut accepted = vec![];
    for (rect, target) in links {
        ensure!(
            rect.iter().all(|v| v.is_finite()) && rect[0] < rect[2] && rect[1] < rect[3],
            "連結範圍無效"
        );
        page_dict(inc, *target)?;
        if !used.iter().any(|r| overlaps(r, rect)) {
            used.push(*rect);
            accepted.push((*rect, *target));
        }
    }
    if accepted.is_empty() {
        return Ok(0);
    }
    // All input is checked by now, so the writes below cannot stop halfway.
    for (rect, target) in &accepted {
        let id = inc.new_document.add_object(dictionary! {
            "Type" => "Annot",
            "Subtype" => "Link",
            "Rect" => rect.iter().map(|v| Object::Real(*v)).collect::<Vec<_>>(),
            "Border" => vec![Object::Integer(0); 3],
            "H" => "N",
            "F" => 4,
            "P" => Object::Reference(page),
            "Dest" => vec![Object::Reference(*target), Object::Name(b"Fit".to_vec())],
        });
        annots.push(Object::Reference(id));
    }
    // A direct array on this page leaves a shared indirect array as it was.
    dict.set("Annots", annots);
    inc.new_document.set_object(page, Object::Dictionary(dict));
    Ok(accepted.len())
}
#[cfg(test)]
mod tests {
    use super::*;
    use lopdf::Document;

    const HIT: Rect = [10., 100., 200., 120.];

    fn reopen(bytes: Vec<u8>) -> IncrementalDocument {
        let doc = Document::load_mem(&bytes).unwrap();
        IncrementalDocument::create_from(bytes, doc)
    }
    // Two pages that carry the same /Annots value.
    fn open(
        annots: impl FnOnce(&mut Document) -> Option<Object>,
    ) -> (IncrementalDocument, ObjectId, ObjectId) {
        let mut doc = Document::with_version("1.5");
        let tree = doc.new_object_id();
        let annots = annots(&mut doc);
        let mut page = dictionary! {
            "Type" => "Page",
            "Parent" => Object::Reference(tree),
            "MediaBox" => [0, 0, 300, 400].map(Object::Integer).to_vec(),
        };
        if let Some(annots) = annots {
            page.set("Annots", annots);
        }
        let first = doc.add_object(page.clone());
        let second = doc.add_object(page);
        doc.set_object(
            tree,
            Object::Dictionary(dictionary! {
                "Type" => "Pages",
                "Kids" => vec![Object::Reference(first), Object::Reference(second)],
                "Count" => 2,
            }),
        );
        let root = doc.add_object(dictionary! {
            "Type" => "Catalog",
            "Pages" => Object::Reference(tree),
        });
        doc.trailer.set("Root", Object::Reference(root));
        let mut bytes = vec![];
        doc.save_to(&mut bytes).unwrap();
        (reopen(bytes), first, second)
    }
    fn annot(subtype: &str, rect: [i64; 4]) -> Object {
        Object::Dictionary(dictionary! {
            "Type" => "Annot",
            "Subtype" => Object::Name(subtype.as_bytes().to_vec()),
            "Rect" => rect.map(Object::Integer).to_vec(),
        })
    }
    fn annots(inc: &IncrementalDocument, page: ObjectId) -> &[Object] {
        match page_dict(inc, page).unwrap().get(b"Annots") {
            Ok(Object::Array(v)) => v,
            _ => panic!("expected a direct array"),
        }
    }

    #[test]
    fn saved_link_is_invisible_and_repeat_calls_add_nothing() {
        let (mut inc, page, target) = open(|_| None);
        let original = inc.get_prev_documents_bytes().to_vec();
        assert_eq!(append(&mut inc, page, &[(HIT, target)]).unwrap(), 1);
        let once = inc.new_document.objects.clone();
        assert_eq!(append(&mut inc, page, &[(HIT, target)]).unwrap(), 0);
        assert!(inc.new_document.objects == once);

        let mut bytes = vec![];
        inc.save_to(&mut bytes).unwrap();
        assert!(bytes.starts_with(&original));
        let mut inc = reopen(bytes);
        assert_eq!(annots(&inc, page).len(), 1);
        assert_eq!(link_rect(&inc, &annots(&inc, page)[0]), Some(HIT));
        let Some(Object::Dictionary(link)) = resolve(&inc, &annots(&inc, page)[0]) else {
            panic!("link missing after saving");
        };
        assert!(*link.get(b"Border").unwrap() == Object::Array(vec![Object::Integer(0); 3]));
        assert!(
            *link.get(b"Dest").unwrap()
                == Object::Array(vec![
                    Object::Reference(target),
                    Object::Name(b"Fit".to_vec())
                ])
        );
        assert!(!link.has(b"AP") && !link.has(b"C"));
        assert!(page_dict(&inc, target).unwrap().get(b"Annots").is_err());

        let before = inc.new_document.objects.clone();
        assert_eq!(append(&mut inc, page, &[(HIT, target)]).unwrap(), 0);
        assert!(inc.new_document.objects == before);
    }
    #[test]
    fn shared_indirect_array_is_kept_for_the_other_page() {
        let mut shared = (0, 0);
        let (mut inc, page, other) = open(|doc| {
            let note = doc.add_object(annot("Text", [0, 0, 20, 20]));
            let link = doc.add_object(annot("Link", [0, 300, 50, 320]));
            shared = doc.add_object(Object::Array(vec![
                Object::Reference(note),
                Object::Reference(link),
            ]));
            Some(Object::Reference(shared))
        });
        let Some(Object::Array(existing)) = object(&inc, shared).cloned() else {
            panic!("shared array missing");
        };
        assert_eq!(append(&mut inc, page, &[(HIT, other)]).unwrap(), 1);
        assert_eq!(annots(&inc, page).len(), 3);
        assert!(annots(&inc, page)[..2] == existing[..]);
        assert!(!inc.new_document.objects.contains_key(&shared));
        assert!(!inc.new_document.objects.contains_key(&other));
    }
    #[test]
    fn overlapping_links_are_skipped_but_touching_ones_are_not() {
        // The link's corners are reversed; the note lies under a new link.
        let (mut inc, page, target) = open(|_| {
            Some(Object::Array(vec![
                annot("Link", [200, 120, 10, 100]),
                annot("Text", [10, 200, 200, 220]),
            ]))
        });
        let links = [
            ([150., 110., 250., 130.], target), // overlaps the existing link
            ([10., 120., 200., 140.], target),  // only shares its top edge
            ([10., 130., 200., 150.], target),  // overlaps the one just added
            ([10., 200., 200., 220.], target),  // covers a note, not a link
        ];
        assert_eq!(append(&mut inc, page, &links).unwrap(), 2);
        let added: Vec<_> = annots(&inc, page)[2..]
            .iter()
            .map(|a| link_rect(&inc, a).unwrap())
            .collect();
        assert_eq!(added, [links[1].0, links[3].0]);
    }
    #[test]
    fn malformed_input_writes_nothing() {
        let bad_annots = [
            Object::Integer(7),
            Object::Reference((999, 0)), // dangling
        ];
        for value in bad_annots {
            let (mut inc, page, target) = open(|_| Some(value));
            let before = inc.new_document.objects.clone();
            assert!(append(&mut inc, page, &[(HIT, target)]).is_err());
            assert!(inc.new_document.objects == before);
        }

        let (mut inc, page, target) = open(|_| None);
        let before = inc.new_document.objects.clone();
        let catalog = match inc.get_prev_documents().trailer.get(b"Root") {
            Ok(Object::Reference(id)) => *id,
            _ => panic!("catalog missing"),
        };
        let far = [10., 200., 200., 220.];
        for bad in [
            ([f32::NAN, 200., 200., 220.], target),
            ([10., 200., f32::INFINITY, 220.], target),
            ([200., 200., 10., 220.], target),
            ([10., 200., 200., 200.], target),
            (far, (999, 0)),
            (far, catalog),
        ] {
            // The valid link in front must not be written either.
            assert!(append(&mut inc, page, &[(HIT, target), bad]).is_err());
            assert!(inc.new_document.objects == before);
        }
        assert!(append(&mut inc, catalog, &[(HIT, target)]).is_err());
        assert_eq!(append(&mut inc, page, &[]).unwrap(), 0);
        assert!(inc.new_document.objects == before);
    }
}
