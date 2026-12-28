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
        { diffs: version.files.map { |file| file.to_h.slice(:old_path, :new_path) } }
      end
    end
  end
end

DiffFile = Struct.new(:old_path, :new_path, :external_diff_offset, :external_diff_size) do
  def binary? = false
end

Version = Struct.new(:id, :diff_type, :external_diff, :slices) do
  def merge_request_id = 17
  def merge_request_diff_files = self

  def files
    (slices || [[0, external_diff.size]]).map.with_index do |(offset, size), i|
      DiffFile.new("old-#{i}", "new-#{i}", offset, size)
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

def reject(stream, reason, slices = nil)
  original = $stderr
  $stderr = StringIO.new
  export([Version.new(10, 1, stream, slices)]) { raise 'Unexpected success' }
rescue SystemExit => error
  raise unless !error.success? && $stderr.string.include?(reason)
ensure
  $stderr = original
end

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
