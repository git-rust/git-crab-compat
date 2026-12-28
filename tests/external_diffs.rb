# Exercise the exporter without Rails, a network connection or a project dump.
require 'stringio'
require 'tmpdir'
require 'json'
require 'digest'

module Gitlab
  VERSION = '19.6.2'
  def self.ee? = false
end

class Project
  def self.find(id)
    raise unless id == 42
  end
end

class MergeRequestDiff
  class << self
    attr_accessor :rows
    def transaction(isolation:)
      raise unless isolation == :repeatable_read
      yield
    end

    def connection = self
    def execute(sql)
      raise unless sql == 'SET TRANSACTION READ ONLY'
    end

    def regular
      self.rows = rows.select { |row| row.diff_type == 1 }
      self
    end

    def where(project_id:, stored_externally:)
      raise unless project_id == 42 && stored_externally == true
      self
    end

    def find_each(&block) = rows.each(&block)
  end
end

module API
  module Entities
    class MergeRequestDiffFull
      def self.represent(version)
        # CE reads patch bytes when serializing an external diff.
        version.files.each { |file| raise 'Read before validation' if file.external_diff_offset.nil? }
        diffs = version.files.map.with_index do |file, index|
          bytes = version.external_diff.string.byteslice(file.external_diff_offset, file.external_diff_size)
          shown = version.rendered&.fetch(index) || { diff: bytes.force_encoding('UTF-8').scrub }
          file.to_h.slice(:old_path, :new_path).merge(shown)
        end
        { diffs: diffs, commits: version.rendered_commits || [] }
      end
    end
  end
end

DiffFile = Struct.new(:old_path, :new_path, :external_diff_offset, :external_diff_size, :binary) do
  def binary? = !!binary
end

Version = Struct.new(:id, :diff_type, :external_diff, :slices, :rendered, :binary) do
  attr_accessor :stored_ids, :commits_count, :rendered_commits

  def merge_request_diff_commits = stored_ids || []

  def commit_shas(mode:)
    raise unless mode == :force_metadata

    # A missing metadata join can drop a row even when the association is not empty.
    merge_request_diff_commits.compact
  end

  def merge_request_id = 17
  def merge_request_diff_files = self

  def files
    (slices || [[0, external_diff.size]]).map.with_index do |(offset, size), i|
      DiffFile.new("old-#{i}", "new-#{i}", offset, size, binary)
    end
  end

  def order(column)
    raise unless column == :relative_order
    files
  end
end

class Remote < StringIO
  def open = yield self
  def file = self
  def exists? = true
  # Gitlab::HttpIO already uses binary mode. Its binmode returns nil.
  def binmode = nil
end

def export(versions)
  Dir.mktmpdir do |dir|
    ENV['FORGE_SOURCE_PROJECT_ID'] = '42'
    ENV['FORGE_EXTERNAL_DIFF_DIR'] = File.join(dir, 'out')
    MergeRequestDiff.rows = versions
    begin
      load File.expand_path('../migration/export-project-external-diffs.rb', __dir__)
    rescue SystemExit
      raise 'Published an incomplete manifest' if File.exist?(File.join(dir, 'out', 'external-diffs.ndjson'))
      raise
    end
    Dir.chdir(ENV.fetch('FORGE_EXTERNAL_DIFF_DIR')) do
      rows = File.readlines('external-diffs.ndjson').map { |line| JSON.parse(line) }
      yield rows
    end
  end
end

bytes = "\x00\xff\n".b
export([Version.new(7, 1, Remote.new(bytes)), Version.new(8, 2, Remote.new('transient'))]) do |rows|
  raise unless rows.map { |row| row['version_id'] } == [7]
  raise if File.exist?('external-diff-8.bin')
  raise unless File.binread(rows.first.fetch('blob')) == bytes
  raise unless rows.first.fetch('sha256') == Digest::SHA256.hexdigest(bytes)
end

export([Version.new(9, 1, Remote.new(''))]) do |rows|
  raise unless rows.first.fetch('size').zero? && File.zero?(rows.first.fetch('blob'))
end

# Empty patches use the same offset as the next file, including at EOF.
slices = [[0, 0], [0, 1], [1, 2], [3, 0]]
export([Version.new(12, 1, Remote.new('abc'), slices)]) do |rows|
  files = rows.first.fetch('metadata').fetch('files')
  raise unless files.map { |file| file.values_at('offset', 'size') } == slices
  raise unless files.map { |file| file.fetch('new_path') } == %w[new-0 new-1 new-2 new-3]
end

def reject(stream, reason, slices = nil, rendered = nil)
  original = $stderr
  $stderr = StringIO.new
  version = Version.new(10, 1, stream, slices, rendered)
  yield version if block_given?
  export([version]) { raise 'Unexpected success' }
rescue SystemExit => error
  raise unless !error.success? && $stderr.string.include?(reason)
ensure
  $stderr = original
end

# The cached count is nullable on older versions. Preserve order and full commit data.
ids = ['f' * 40, 'a' * 40]
commits = ids.map { |id| { 'id' => id, 'title' => 'Change' } }
legacy = Version.new(18, 1, Remote.new(''))
legacy.stored_ids = ids
legacy.rendered_commits = commits
empty = Version.new(19, 1, Remote.new(''))
empty.commits_count = 0
# The UI display limit must not truncate the exported commit list.
long = Version.new(20, 1, Remote.new(''))
long.commits_count = 101
long.stored_ids = (1..101).map { |id| format('%040x', id) }
long.rendered_commits = long.stored_ids.map { |id| { 'id' => id } }
export([legacy, empty, long]) do |rows|
  raise unless rows.map { |row| row.dig('metadata', 'commits') } == [commits, [], long.rendered_commits]
end

[[], commits.take(1), commits.reverse, commits + commits, [commits.first, {}]].each do |shown|
  reject(Remote.new(''), 'Commit IDs differ') do |version|
    version.stored_ids = ids
    version.rendered_commits = shown
  end
end

[[[ids.first, nil], nil], [ids.take(1), 2], [ids.take(1), 0]].each do |stored, count|
  reject(Remote.new(''), 'Incomplete commit metadata') do |version|
    version.stored_ids = stored
    version.commits_count = count
    version.rendered_commits = commits.take(1)
  end
end

# CE reopens the object to serialize the patches. A stale read or a swap
# can preserve every offset, length and path, including a rename-only file.
a = "@@ -1 +1 @@\n-x\n+A\t \r\n"
b = "@@ -1 +1 @@\n-y\n+B\t \r\n"
n = a.bytesize
slices = [[0, n], [n, 0], [n, n]]
render = lambda do |data|
  slices.map { |offset, size| { diff: data.byteslice(offset, size) } }
end
export([Version.new(13, 1, Remote.new(a + b), slices, render.call(a + b))]) do |rows|
  raise unless rows.first.dig('metadata', 'files').all? { |file| !file.key?('diff') }
end
reject(Remote.new(a + b), 'Patch bytes differ', slices, render.call(b + a))
reject(Remote.new(a + b), 'Patch bytes differ', slices, render.call(a + b.sub('+B', '+C')))
reject(Remote.new(''), 'Patch bytes differ', nil, [{ diff: 'unexpected' }])
reject(Remote.new(a), 'Patch bytes differ', nil, [{}])
reject(Remote.new(''), 'Patch bytes differ', nil, [{ diff: nil }])

# CE can omit or transform the rendered text in these cases.
export([
  Version.new(14, 1, Remote.new(a), nil, [{ diff: '', too_large: true }]),
  Version.new(15, 1, Remote.new(b), nil, [{ diff: '', collapsed: true }]),
  Version.new(16, 1, Remote.new(a), nil, [{ diff: 'Binary files differ' }], true),
  Version.new(17, 1, Remote.new(a.b + "\xff".b), nil, [{ diff: 'converted' }])
]) { |rows| raise unless rows.size == 4 }

missing = Remote.new('')
def missing.exists? = false
reject(missing, 'Missing external diff')
unavailable = Remote.new('')
def unavailable.open = nil
reject(unavailable, 'Missing external diff')
short = Remote.new('short')
def short.size = 10
reject(short, 'Incomplete external diff')

# The object can agree with its own length but disagree with CE's file rows.
reject(Remote.new(''), 'File slices do not cover', [[0, 1]])
reject(Remote.new('ab'), 'File slices do not cover', [[0, 1]])
reject(Remote.new('ab'), 'Invalid file slice', [[0, 1], [0, 1]])
reject(Remote.new('ab'), 'Invalid file slice', [[0, 1], [2, 1]])
reject(Remote.new('ab'), 'Invalid file slice', [[1, 1], [0, 1]])
reject(Remote.new(''), 'Invalid file slice', [[0, -1], [-1, 1]])
reject(Remote.new(''), 'Invalid file slice', [[0, nil]])
reject(Remote.new(''), 'Invalid file slice', [[nil, 0]])
reject(Remote.new(''), 'Invalid file slice', [[0.0, 0]])

limit = 8 * 1024 * 1024
export([Version.new(11, 1, Remote.new('x' * limit))]) do |rows|
  raise unless rows.first.fetch('size') == limit
end
reject(Remote.new('x' * (limit + 1)), 'exceeds 8 MiB')
