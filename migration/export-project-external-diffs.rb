# Run inside a GitLab CE 19.6.2 snapshot for one project.
require 'digest'
require 'json'
require 'tempfile'

abort 'Expected GitLab CE 19.6.2' unless Gitlab::VERSION == '19.6.2' && !Gitlab.ee?

project_id = Integer(ENV.fetch('FORGE_SOURCE_PROJECT_ID'))
directory = ENV.fetch('FORGE_EXTERNAL_DIFF_DIR')
limit = 8 * 1024 * 1024
Dir.mkdir(directory, 0o700)

Tempfile.create(['external-diffs', '.ndjson'], directory) do |manifest|
  MergeRequestDiff.transaction(isolation: :repeatable_read) do
    MergeRequestDiff.connection.execute('SET TRANSACTION READ ONLY')
    Project.find(project_id)
    # Match the regular versions exposed by MergeRequest#merge_request_diffs.
    MergeRequestDiff.regular.where(project_id: project_id, stored_externally: true).find_each do |version|
      uploader = version.external_diff
      bytes = uploader.open do |file|
        file.binmode # Gitlab::HttpIO returns nil here.
        data = file.read(limit + 1) || ''.b
        abort "External diff #{version.id} exceeds 8 MiB" if data.bytesize > limit
        abort "Incomplete external diff #{version.id}" unless data.bytesize == file.size
        data
      end
      # CarrierWave can report a size of zero for a missing object.
      abort "Missing external diff #{version.id}" if bytes.nil? || (bytes.empty? && !uploader.file&.exists?)

      # The API serializer may seek into the object for each patch.
      files = version.merge_request_diff_files.order(:relative_order).to_a
      expected_offset = 0
      files.each do |file|
        size = file.external_diff_size
        unless expected_offset.eql?(file.external_diff_offset) && size.is_a?(Integer) && size >= 0
          abort "Invalid file slice for external diff #{version.id}"
        end
        expected_offset += size
      end
      abort "File slices do not cover external diff #{version.id}" unless expected_offset == bytes.bytesize

      # CE reads commit IDs from SQL but renders commits through Gitaly. A missing
      # repository can yield an empty list, and a metadata join can omit a row.
      ids = version.commit_shas(mode: :force_metadata)
      count = version.merge_request_diff_commits.count
      unless ids.size == count && (version.commits_count.nil? || version.commits_count == count) &&
          ids.all? { |id| id.is_a?(String) && !id.empty? }
        abort "Incomplete commit metadata for external diff #{version.id}"
      end

      detail = JSON.parse(API::Entities::MergeRequestDiffFull.represent(version).to_json)
      commits = detail['commits']
      unless commits.is_a?(Array) && commits.map { |commit| commit.is_a?(Hash) && commit['id'] } == ids
        abort "Commit IDs differ for external diff #{version.id}"
      end

      diffs = detail.fetch('diffs')
      abort "File metadata differs for external diff #{version.id}" unless files.size == diffs.size

      slices = files.zip(diffs).map do |file, diff|
        unless file.old_path == diff.fetch('old_path') && file.new_path == diff.fetch('new_path')
          abort "File order differs for external diff #{version.id}"
        end
        # CE reopens the object to render the version. Compare empty changes
        # and plain ASCII hunks only, where CE preserves each byte.
        binary = file.binary?
        unless binary || diff['too_large'] || diff['collapsed']
          patch = bytes.byteslice(file.external_diff_offset, file.external_diff_size).b
          plain = patch.empty? || patch.start_with?('@@ ')
          if plain && patch != diff['diff'] && !patch.match?(/[^\t\r\n\x20-\x7e]/)
            abort "Patch bytes differ for external diff #{version.id}"
          end
        end
        diff.except('diff').merge(offset: file.external_diff_offset, size: file.external_diff_size,
          binary: binary)
      end
      blob_name = "external-diff-#{version.id}.bin"
      File.open(File.join(directory, blob_name), 'wb', 0o600) { |file| file.write(bytes) }
      row = detail.slice('created_at', 'base_commit_sha', 'start_commit_sha', 'head_commit_sha').merge(
        source_project: project_id, source_review: version.merge_request_id, version_id: version.id,
        blob: blob_name, sha256: Digest::SHA256.hexdigest(bytes), size: bytes.bytesize,
        metadata: detail.slice('state', 'patch_id_sha', 'real_size', 'commits').merge(files: slices))
      manifest.puts(JSON.generate(row))
    end
  end
  manifest.flush
  File.rename(manifest.path, File.join(directory, 'external-diffs.ndjson'))
end
