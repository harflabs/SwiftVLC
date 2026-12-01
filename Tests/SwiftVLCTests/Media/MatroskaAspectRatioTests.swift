@testable import SwiftVLC
import CLibVLC
import Foundation
import Testing

/// Issue 264: a Matroska track that stores its display size as an aspect
/// ratio (DisplayUnit 3, which FFmpeg writes for every track with non-square
/// pixels) was demuxed with its sample aspect ratio inverted, so anamorphic
/// video was drawn at roughly half its width. Native patch 0074 carries the
/// upstream fix; the published engine still inverts the ratio.
extension Integration {
  @Suite(.tags(.media))
  struct MatroskaAspectRatioTests {
    @Test(
      .enabled(
        if: ProcessInfo.processInfo.environment["SWIFTVLC_NATIVE_SEEK_TESTS"] == "1",
        "Requires the rebuilt release XCFramework"
      )
    )
    func `a display aspect ratio becomes the sample aspect ratio it describes`() async throws {
      let url = try #require(Bundle.module.url(
        forResource: "anamorphic-dar", withExtension: "mkv", subdirectory: "Fixtures/playback"
      ))
      let media = try Media(url: url)
      _ = try await media.parse(timeout: .seconds(10), instance: TestInstance.shared)

      let tracklist = try #require(libvlc_media_get_tracklist(media.pointer, libvlc_track_video))
      defer { libvlc_media_tracklist_delete(tracklist) }
      try #require(libvlc_media_tracklist_count(tracklist) == 1)
      let video = try #require(libvlc_media_tracklist_at(tracklist, 0).pointee.video?.pointee)

      // 64x48 stored pixels flagged for a 2:1 picture: each pixel is 3:2.
      #expect(video.i_width == 64)
      #expect(video.i_height == 48)
      #expect(video.i_sar_num == 3)
      #expect(video.i_sar_den == 2)
    }
  }
}
