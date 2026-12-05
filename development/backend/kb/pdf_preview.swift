import AppKit
import Foundation
import PDFKit
import Vision

struct Marker: Encodable {
    let x: CGFloat
    let y: CGFloat
    let width: CGFloat
    let height: CGFloat
}

struct Preview: Encodable {
    let page: Int
    let png: String
    let locator: String
    let markers: [Marker]
}

func searchableUnits(_ text: String) -> (units: String, positions: [Int]) {
    let kept = text.utf16.enumerated().filter { _, unit in
        guard let scalar = UnicodeScalar(unit) else { return true }
        return unit != 0 && !CharacterSet.whitespacesAndNewlines.contains(scalar)
    }
    return (String(decoding: kept.map { $0.element }, as: UTF16.self), kept.map { $0.offset })
}

func uniqueRange(in text: String, matching fragment: String) -> NSRange? {
    let indexed = searchableUnits(text)
    let needle = searchableUnits(fragment).units
    let haystack = indexed.units as NSString
    guard !needle.isEmpty else { return nil }
    let match = haystack.range(of: needle, options: [.literal])
    guard match.location != NSNotFound else { return nil }
    let afterStart = match.location + 1
    let remaining = NSRange(location: afterStart, length: haystack.length - afterStart)
    guard haystack.range(of: needle, options: [.literal], range: remaining).location == NSNotFound else { return nil }
    let first = indexed.positions[match.location]
    let last = indexed.positions[NSMaxRange(match) - 1]
    return NSRange(location: first, length: last - first + 1)
}

func mark(_ box: CGRect, in extent: CGRect) -> Marker? {
    let visible = box.intersection(extent)
    guard !visible.isNull && !visible.isEmpty else { return nil }
    return Marker(x: visible.minX / extent.width, y: (extent.height - visible.maxY) / extent.height,
                  width: visible.width / extent.width, height: visible.height / extent.height)
}

func ocrMarkers(for fragment: String, in image: CGImage) throws -> [Marker] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    let supported = (try? request.supportedRecognitionLanguages()) ?? []
    let languages = ["zh-Hans", "zh-Hant", "en-US"].filter { supported.contains($0) }
    if !languages.isEmpty { request.recognitionLanguages = languages }
    if #available(macOS 13.0, *) { request.automaticallyDetectsLanguage = true }
    try VNImageRequestHandler(cgImage: image).perform([request])
    let candidates = (request.results ?? []).compactMap { $0.topCandidates(1).first }
    let combined = candidates.map(\.string).joined(separator: "\n")
    guard let target = uniqueRange(in: combined, matching: fragment) else { return [] }
    var offset = 0
    var markers: [Marker] = []
    let unitSquare = CGRect(x: 0, y: 0, width: 1, height: 1)
    for candidate in candidates {
        let size = candidate.string.utf16.count
        let overlap = NSIntersectionRange(target, NSRange(location: offset, length: size))
        if overlap.length > 0 {
            let local = NSRange(location: overlap.location - offset, length: overlap.length)
            guard let range = Range(local, in: candidate.string),
                  let rect = try candidate.boundingBox(for: range)?.boundingBox,
                  let marker = mark(rect, in: unitSquare) else { return [] }
            markers.append(marker)
        }
        offset += size + 1
    }
    return markers
}

let args = CommandLine.arguments
guard args.count == 4, let number = Int(args[2]), number > 0,
      let document = PDFDocument(url: URL(fileURLWithPath: args[1])),
      let page = document.page(at: number - 1), let original = page.pageRef,
      let fragment = String(data: FileHandle.standardInput.readDataToEndOfFile(), encoding: .utf8) else { exit(2) }

let box = original.getBoxRect(.cropBox)
let quarterTurn = original.rotationAngle % 180 != 0
let points = CGSize(width: quarterTurn ? box.height : box.width, height: quarterTurn ? box.width : box.height)
guard points.width.isFinite && points.height.isFinite && points.width > 0 && points.height > 0 else { exit(3) }
let scale = 1900 / max(points.width, points.height)
let width = max(1, Int(points.width * scale))
let height = max(1, Int(points.height * scale))
let extent = CGRect(x: 0, y: 0, width: width, height: height)
let pageTransform = original.getDrawingTransform(.cropBox, rect: CGRect(origin: .zero, size: points),
                                                 rotate: 0, preserveAspectRatio: true)
let transform = pageTransform.concatenating(CGAffineTransform(
    scaleX: CGFloat(width) / points.width, y: CGFloat(height) / points.height
))
guard let drawing = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                              bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { exit(3) }
drawing.setFillColor(red: 1, green: 1, blue: 1, alpha: 1)
drawing.fill(extent)
drawing.concatenate(transform)
drawing.drawPDFPage(original)
guard let image = drawing.makeImage(),
      let png = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else { exit(3) }

var markers: [Marker] = []
var locator = "native"
if args[3] == "ocr" || (page.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
    locator = "ocr"
    markers = (try? ocrMarkers(for: fragment, in: image)) ?? []
} else if let text = page.string, let range = uniqueRange(in: text, matching: fragment),
          let selection = page.selection(for: range) {
    markers = selection.selectionsByLine().compactMap { line in
        mark(line.bounds(for: page).applying(transform), in: extent)
    }
}

let output = Preview(page: number, png: png.base64EncodedString(), locator: markers.isEmpty ? "page" : locator, markers: markers)
FileHandle.standardOutput.write(try JSONEncoder().encode(output))
