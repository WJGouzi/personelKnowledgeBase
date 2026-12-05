import AppKit
import Foundation
import ImageIO
import PDFKit
import Vision

struct PageResult: Encodable {
    let page: Int
    let text: String
    let error: Bool
}

let args = CommandLine.arguments
guard args.count > 2 else { exit(2) }
let input = URL(fileURLWithPath: args[1])
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
let supported = (try? request.supportedRecognitionLanguages()) ?? []
let languages = ["zh-Hans", "zh-Hant", "en-US"].filter { supported.contains($0) }
if !languages.isEmpty { request.recognitionLanguages = languages }
if #available(macOS 13.0, *) { request.automaticallyDetectsLanguage = true }

func readText(_ image: CGImage) throws -> String {
    try VNImageRequestHandler(cgImage: image).perform([request])
    return (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
}

if args[2] == "--image" {
    guard let source = CGImageSourceCreateWithURL(input as CFURL, nil),
          let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: 3000,
          ] as CFDictionary) else { exit(2) }
    FileHandle.standardOutput.write(try JSONEncoder().encode(try readText(image)))
    exit(0)
}

guard let document = PDFDocument(url: input) else { exit(2) }
var output: [PageResult] = []
for argument in args.dropFirst(2) {
    autoreleasepool {
        guard let number = Int(argument), let page = document.page(at: number - 1) else { return }
        let bounds = page.bounds(for: .mediaBox)
        let scale = 2300 / max(bounds.width, bounds.height, 1)
        let size = CGSize(width: max(1, bounds.width * scale), height: max(1, bounds.height * scale))
        let thumbnail = page.thumbnail(of: size, for: .mediaBox)
        var rectangle = CGRect(origin: .zero, size: size)
        guard let image = thumbnail.cgImage(forProposedRect: &rectangle, context: nil, hints: nil) else {
            output.append(PageResult(page: number, text: "", error: true))
            return
        }
        do {
            output.append(PageResult(page: number, text: try readText(image), error: false))
        } catch {
            output.append(PageResult(page: number, text: "", error: true))
        }
    }
}
FileHandle.standardOutput.write(try JSONEncoder().encode(output))
