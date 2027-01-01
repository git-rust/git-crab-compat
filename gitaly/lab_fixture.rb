# Prepare the Gitaly labs inside a disposable, offline Omnibus CE container.
require 'json'
require 'securerandom'

module AdapterLabFixture
  module_function

  def account(admin)
    name = "lab#{SecureRandom.hex(8)}"
    response = Users::CreateService.new(admin, username: name, name: name, email: "#{name}@example.invalid",
      organization_id: Organizations::Organization.default_organization.id, admin: false,
      skip_confirmation: true, force_random_password: true).execute
    raise unless response.success?

    user = response.payload.fetch(:user)
    raise unless user.username == name && user.active? && user.confirmed? && !user.admin?

    user
  end

  def project(owner, path)
    result = Projects::CreateService.new(owner, name: path, path: path, default_branch: 'main',
      visibility_level: Gitlab::VisibilityLevel::PRIVATE, initialize_with_readme: true, skip_wiki: true).execute
    raise unless result.persisted? && result.errors.empty? && result.private? && result.id.positive?
    raise unless result.full_path == "#{owner.username}/#{path}" && result.default_branch == 'main'

    result
  end

  def repository_path(project)
    repo = project.repository.raw_repository
    raise unless repo.storage == 'default' && project.repository.commit('HEAD')
    raise unless repo.relative_path.match?(%r{\A@hashed/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{64}\.git\z})

    repo.relative_path
  end

  def run
    stage = 'isolation'
    raise unless ENV['GITCRAB_DISPOSABLE_LAB'] == '1' && File.file?('/.dockerenv') &&
      Dir.children('/sys/class/net') == ['lo']

    stage = 'edition'
    raise unless Rails.env.production? && Gitlab::VERSION == '19.6.2' && !Gitlab.ee?

    stage = 'accounts'
    admin = User.admins.active.first!
    owner = account(admin)
    peer = account(admin)

    stage = 'projects'
    first = project(owner, 'adapter-lab')
    second = project(owner, 'adapter-control')
    raise unless Ability.allowed?(owner, :admin_project, first) && Ability.allowed?(owner, :create_work_item, first)
    raise if Ability.allowed?(peer, :read_project, first)

    stage = 'commits'
    %w[main race].each do |branch|
      result = Files::CreateService.new(first, owner, start_branch: 'main', branch_name: branch,
        file_path: "#{branch}.txt", file_content: "#{branch}\n",
        commit_message: "Add README example for #{branch}").execute
      raise unless result[:status] == :success
    end

    stage = 'history'
    repo = first.repository
    main = repo.commit('main')
    raise unless main.id == repo.commit('HEAD').id && main.title.include?('README')
    raise unless main.parent_ids.one? && repo.blob_at(main.parent_ids.first, 'README.md')
    raise unless repo.blob_at(main.id, 'README.md')
    raise unless repo.commit('race').parent_ids == [main.id]

    stage = 'storage'
    paths = [repository_path(first), repository_path(second)]
    raise if paths.first == paths.last

    puts JSON.generate(first: paths.first, second: paths.last, project: first.full_path,
      id: first.id, owner: owner.username, peer: peer.username)
  rescue StandardError
    abort "Adapter fixture failed at #{stage}"
  end
end

AdapterLabFixture.run
